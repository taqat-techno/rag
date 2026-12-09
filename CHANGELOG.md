# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [3.6.0] — 2026-12-09

Search ranks by meaning and by exact words together, and chunks are sized to
what the embedding model can actually read. Measured on 245 labelled queries
against a real 23-project index (270,078 chunks): the right file was in the
first 10 results for 90.2% of queries, against 83.3% on 3.5.3; for exact code
symbols, 97.6% against 87.8%.

**An existing index keeps working unchanged and gets none of this until its
collections are re-created.** The lexical half of a collection cannot be added
in place, so collections built before 3.6.0 are searched exactly as before. The
dashboard, `rag status` and the MCP `index_status` tool now say so, and say
which of two things to do:

- **One collection per project** (`collection_strategy = "per_project"`): run a
  full rebuild (`rag rebuild`, or Rebuild in the admin panel). A rebuild builds
  each project into a new collection and swaps it in. It can take an hour or
  more on a large index, and search keeps answering from the current index
  while it runs (see Fixed).
- **Shared layout** (the default): a rebuild does **not** help, because it
  re-indexes inside the one existing collection. Switch layout with
  `rag storage strategy per_project`, which re-indexes into new collections and
  keeps the current index until `rag storage reclaim`.

### Added

- **Hybrid search** (#29). New collections carry a BM25 sparse vector beside
  the dense one, and a query is ranked by fusing both (reciprocal-rank fusion).
  It runs in the storage engine; no second model is loaded. `score` and
  `confidence` in every response are still the dense cosine similarity and the
  0.3 threshold still applies to it, so callers that read those numbers see
  the same scale: the order of results changes, not their scores.
  `retrieval_mode = "dense"` (`RAG_RETRIEVAL_MODE`) turns fusion off.
- **A retrieval evaluation harness** (#27), `scripts/eval_retrieval.py`. It
  scores a labelled query set against a synthetic corpus, a copy of an
  installation, or a running service, saves a baseline, and fails when a
  candidate regresses against it. It refuses to open a live installation's
  data directory or its engine ports.
- **An ONNX embedding runtime, off by default** (#32).
  `encoder_backend = "onnx"` (`RAG_ENCODER_BACKEND`) computes embeddings
  without PyTorch. On the real index, queries embedded by ONNX found the same
  files in the first 10 as PyTorch for every query group. The default stays
  `torch`; the published installers still bundle PyTorch.
- **Dart / Flutter source is indexed.** `.dart` files were not in the language
  table, so a project in `code` or `general` mode silently skipped every one of
  them (a Flutter app with 204 Dart files indexed only its 38 config and doc
  files). They are now classified as code and chunked by the brace-language
  extractor, with class and function names as symbols. Generated Dart
  (`*.g.dart`, `*.freezed.dart`, `*.mocks.dart`) and the `.dart_tool/` cache are
  ignored by default and labelled generated. Re-index a Flutter project after
  upgrading to pick its code up.

### Changed

- **Chunk size is counted by the embedding model's own tokenizer, and defaults
  to 256 tokens with 64 of overlap** (#28). It was 400 and 100 *estimated*
  tokens, while the model reads at most 256: the end of every long chunk was
  embedded as nothing and could not be found by meaning. No chunk now exceeds
  the model's window, context header included. A `chunk_size` above 256 in an
  existing config still loads and saves; it is capped when chunking. Files are
  re-chunked at the new size as they are re-indexed, so an index is mixed until
  a full re-index.
- **`retrieval_mode = "dense"` on a re-indexed 3.6.0 index ranks worse than
  3.5.3 did** (80.0% against 83.3% in the first 10 on the same queries). The
  smaller chunks rely on the lexical half. Treat `dense` as a fallback, not as
  the previous behaviour.
- **A new collection starts with 2 storage segments instead of one per CPU
  core.** The engine reserves disk per segment, so on an 8-core machine a
  53-chunk project occupied 705 MB; a freshly created collection now occupies
  about 241 MB. Existing collections are not changed.

### Fixed

- **Search keeps answering during a rebuild.** A rebuild held the service lock
  from its first file to its last, and every search needs that lock, so search
  returned nothing until the rebuild finished: 72 minutes on a 29-project
  index. The lock is now taken only to write each file's vectors while a
  replacement is built, and once for the swap. A project removed or re-pointed while its replacement is being
  built is no longer adopted; that project is reported as failed and keeps
  whatever it had.
- **One very large file no longer stops search while it is indexed.** Text was
  embedded while holding the lock search needs, in a rebuild and in ordinary
  indexing alike, so a single file of 37,209 chunks stopped search for ten
  minutes. Embedding now happens outside that lock, 64 chunks at a time, and a
  waiting search goes ahead of the next 64.
- **One dropped connection no longer leaves the service unreachable.** On
  Windows, a client that gave up while the service was busy could make it stop
  listening for good: the process kept running, so nothing restarted it, and
  search stayed down until someone restarted the service by hand (seen 14
  minutes into a rebuild of 3.6.0-rc.4). The service now uses an event loop
  that keeps listening after a failed connection, and it checks its own port:
  if the port refuses connections twice in a row while the process is up, the
  service exits with a failure so the supervisor restarts it.
- **The encoder used the settings it was given.** It re-read configuration from
  disk when constructed, so a service started with one configuration could
  embed with another's runtime, and an installation whose on-disk config did
  not validate could not index at all.

### Known limitations

* **Something can start the service while the installer is still copying
  files.** The installer stops every RAG Tools process and disables both
  scheduled tasks before replacing anything, but on two installs (rc.4, rc.5)
  the service was started about two seconds before copying finished. It then
  runs without the file watcher (`watcher_not_running` on `/health`). What
  started it is not yet identified. Workaround: restart the service once after
  upgrading (`rag service stop`, then `rag service start`).
* **`rag service stop` can take more than 6 seconds and then force-kills the
  service.** The managed engine keeps running and the next start reattaches to
  it; no data is lost. Seen on 3.6.0-rc.4 and rc.5.
* **A full rebuild logs "Re-indexing one project" for every project** when it
  replays changes captured during the rebuild. The projects are not re-indexed
  again; the warning is misleading.
* **A rebuild can leave a superseded collection it could not drop** ("Access
  is denied" from the engine on Windows). It is reported as an orphan, not a
  failure; `rag storage reap` lists it and `rag storage reap --apply` drops
  it once it has been orphaned past the grace period.

---

## [3.5.4] — 2026-12-08

A patch release: two ways an index could lose data are closed, CLI commands
that crashed or said something untrue are fixed, autostart can be turned off,
and the documentation matches the code. No state-database or Qdrant format
change. One config key changes meaning: `[startup] enabled` is now read (see
Changed).

### Fixed

- **An all-projects index run no longer purges projects it did not scan**
  (#54). A project that was disabled, or whose folder was missing (an
  unplugged drive, a renamed folder), had its whole index deleted by the next
  all-projects incremental run, because its files were absent from the scan.
  Those projects' rows are now left alone.
- **Offline `rag rebuild` rebuilds the configured projects** (#51). With the
  service stopped it deleted the store and state DB, then re-indexed through
  the legacy v1 pipeline, which treats every subdirectory of `content_root` as
  a project: the real index was replaced by whatever folders sat under the
  current directory. It now rebuilds `[[projects]]` through the same pipeline
  the service uses.
- **`rag ignore list` and `rag ignore test` work again** (#52); both raised
  `TypeError`. New `--project <id>` applies the rules the scanner uses for that
  project (its folder, global + project patterns, secret allowlist). Without
  it, a folder is checked against global rules only, and the output says so.
  `test` also reports secret-bearing files.
- **`rag project remove` says what will happen to the index** (#53). It
  promised "Indexed data will be kept" while the service deletes it. With the
  service running the prompt now says the data will be deleted; offline (only
  the config changes) it says the data is not deleted now.
- **`rag service install` reports failure** (#55). A failed registration
  printed "installed"; it now exits 1. It prints the registered task name and
  command instead of stale literals.
- **Autostart can be turned off** (#56). A packaged service re-registered a
  removed login task on every start, and the installer's "Start automatically"
  box was overridden on first boot. `rag service uninstall` and an unticked
  installer box now record the opt-out, and the service respects it.
  Uninstalling the app is not that choice: the uninstaller removes the task
  with `rag service uninstall --keep-config` and leaves `config.toml`
  byte-for-byte unchanged (#63).
- **Implicit search scope on case-sensitive volumes and network paths**
  (`/api/scope`, added in 3.5.3). Folder case is judged by the filesystem
  (device + inode), not by the platform. A network (UNC) or relative `cwd` is
  never passed to `stat`, so an unauthenticated caller cannot make the service
  open an SMB connection to a host it names.

### Changed

- **`[startup] enabled` (`startup_enabled`) is tri-state.** Unset (the new
  default, and every existing config): a packaged service registers its login
  task on first boot, as before. `false`: it never re-registers one. `true`:
  written by `rag service install`. Through 3.5.3 the default was `false` and
  the key was never read. `GET /api/config` reports `null` when unset.
- **Documentation** (#42): every wiki page re-validated against the code;
  `CLAUDE.md`, `RELEASING.md` and docstrings corrected where they
  contradicted it.

---

## [3.5.3] — 2026-12-07

A patch release: MCP sessions start fast and stay connected when the service is
down, unscoped searches use the project the session is working in, log files
rotate on Windows, searches are counted, the watcher recovers from its own
failures, and the HTTP API refuses requests a web page could forge. `runtime.db`
gains a `searches` table (added in place; `user_version` stays 1, so 3.5.2 still
opens it after a downgrade). No config, state-database or Qdrant format change.

### Fixed

- **The MCP handshake no longer waits for the service or the model** (#17). The
  server answers `initialize` at once and decides its mode on the first tool
  call; measured 0.59 s with the service down. With a managed or external
  engine and the service stopped, tools now say the service is not running and
  how to start it — not "run `rag index`" — and the session picks the service up
  without a restart (it re-probes every 2 s).
- **A search with no `project=` uses the session's project** (#18). The MCP
  server resolves `CLAUDE_PROJECT_DIR` (else its working directory) to exactly
  one indexed project and names it on the first line of the result
  (`[RAG scope: project=<id> — resolved from ...]`). A folder that matches no
  project, or only contains projects, is refused with the candidates listed;
  nothing is ever searched across every project implicitly. Owner profile only.
  New read-only route `GET /api/scope?cwd=`, filtered by `X-Client-Profile`.
- **A project added while the service runs indexes on the first try** (#19). In
  `per_project` mode its first index failed with `UnknownProject`, because the
  project registry was synced only at startup.
- **`service.log` rotates on Windows** (#20). The supervisor and the service
  child held the file as stdout, so it could never be renamed; one install
  reached a 304 MB `service.log.1` of rollover tracebacks. Child output now goes
  to `service.stdout.log` (new `tail_logs` source `service-output`); a failed
  rollover backs off for 60 s instead of retrying on every record; the engine
  drops its per-request access log.
- **`rag service stop` no longer orphans the engine on Windows.**
  `os.kill(pid, SIGINT)` is `TerminateProcess` there; the service now raises
  SIGINT in-process so shutdown runs.
- **The watcher restarts after a failure inside its loop** (#25). The failure
  was caught and the watcher returned as if stopped on purpose, so the retry,
  the backoff and the "gave up" banner never ran: it stopped for good behind
  one log line.
- **A file that vanishes mid-run is skipped, not an error** (#25). One file
  deleted between the scan and the read aborted the whole incremental run with
  `Indexing error ... No such file or directory`.
- **Intermittent `timed out` during indexing** (#25). The engine client
  inherited a 5 s request limit, and deleting a file's old vectors from a large
  collection took 8.6 s and 11.4 s in the engine log — it finished after the
  client had given up. The limit is now 60 s and deletes are retried like
  upserts.
- **Text search output prints each path once** (#22) — `rag/docs/x.md`, not
  `rag/rag/docs/x.md` — labels each compact result with its score and
  confidence, and no longer merges different sections of one document. The
  structured `file_path` is unchanged.

### Added

- **Search telemetry** (#21): every search through `/api/search`,
  `/api/dev-search` and `/api/definitions` is recorded in `runtime.db`
  (client, tool, projects, result count, top score, latency, outcome). Query
  text is **off** by default (`usage_record_query_text`). Read it with
  `GET /api/usage` or `rag usage`. Retention: 90 days and 200,000 rows by
  default, pruned by a maintenance task.
- **Host and Origin checks on the HTTP API** (#24). A request whose `Host` is
  not a loopback name is refused (`403 HOST_NOT_ALLOWED`), and a write carrying
  another site's `Origin` is refused (`403 ORIGIN_NOT_ALLOWED`). This closes
  DNS-rebinding and cross-site-POST access from a web page in the user's
  browser. Clients that call `127.0.0.1` or `localhost` and send no `Origin`
  are unaffected. New setting `allowed_hosts` for any other name. This is not
  authentication: any local process can still call the API.
- **A published v1 HTTP contract** (#23): the routes and fields external
  clients read are listed in the HTTP API reference, additive-only within
  major version 3, and pinned by `tests/test_http_contract_v1.py`.
- **Per-phase start-up timing** (#26): one `Startup timing: ...` line in
  `service.log` once the service is ready, measured from process creation.
- **`snippet_chars`** on `/api/search` (50–20,000, default 600) and on the MCP
  `search_knowledge_base` tool.

### Changed

- `top_k` on `/api/search` and `/api/dev-search` is bounded to 1–500 (a larger
  value returns 422). The largest known client sends 120.
- The build fails, instead of warning, when the frozen bundle cannot print its
  version or import what the service needs (`rag smoke-imports`). This caught
  transformers' `kernels` package shipping without its data file.

---

## [3.5.2] — 2026-11-06

A patch release: indexing stops walking what it was told to ignore, and stops
walking projects it was not asked about. No config, state-database or Qdrant
format change; upgrading from 3.5.1 (or 3.4.0) needs no migration.

### Fixed

- **Ignored directories are no longer walked.** The scanner descended into every
  directory and applied ignore rules to files afterwards, so a project with an
  ignored `.claude/worktrees/` checkout walked ~70,000 `node_modules` entries on
  every incremental scan and logged them as "already-visited (link loop)", and
  unreadable links inside an ignored `.venv` were logged as unreadable. Ignore
  rules now prune directories before descent. A spec containing a `!` negation
  is never used to prune, so re-included files still index. Measured on the
  reporting machine: 60,016 → 335 directories listed, 58 s → 1 s, identical file set.
- **A project-scoped index walks only that project.** A watcher tick for one
  project scanned every configured project and filtered afterwards — minutes on
  a large configuration, holding the index mutex so later ticks and queued jobs
  waited. Nested-project exclusion is unchanged.
- **Edits queued during an incremental run are no longer stranded.** A watcher
  tick that lost the mutex queued its changes, but only rebuilds and service
  start drained that queue, so the edit sat unindexed until the next edit or
  boot. Incremental runs now drain it before releasing the mutex.
- **The MCP tool-access note on `/config` says what to do, in order.** It named
  two different remedies and never said the toggles need *Save changes*. It now
  says: save, then restart Claude Code — the MCP server builds its tool list once,
  at launch, and Claude Code does not restart it on its own.

### Changed

- **The macOS arm64 build moved from GitHub's `macos-14` runner to `macos-15`**,
  because GitHub retired `macos-14` on 2026-11-02. Same architecture and
  Python toolchain; report it if the macOS zip fails to start on macOS 14.
- **Intel macOS (best-effort, no artifact) pins a dependency line that runs on
  torch 2.2.2.** sentence-transformers < 6, transformers < 5 and numpy < 2 on
  `darwin`/`x86_64` only; every other platform is unaffected.

---

## [3.5.1] — 2026-08-01

**Upgrading from 3.3.0, 3.4.0 or 3.5.0 was unsafe. This release fixes it.**

### If you are on 3.3.0, 3.4.0 or 3.5.0, read this first

Installing 3.5.0 over any of those versions could fail **mid-write**, leaving a
mixed installation: `_internal\python312.dll` deleted or unloadable, `rag.exe`
refusing to start, the uninstall registry entry still naming the old version,
and the service never coming back. The v3.5.0 advisory described that state.
**It is resolved here**, and the resolution was measured rather than reasoned.

**The cause.** From 3.3.0 onward the installation supervises a *native* engine
process, `qdrant.exe`, living at `<install>\bin\`. It loads the Microsoft C
runtime — `msvcp140.dll`, `vcruntime140.dll`, `vcruntime140_1.dll` — out of
`<install>\_internal\`, the PyInstaller payload directory, because Windows
resolves those from the application directory. The installer's `[InstallDelete]`
removes `{app}\_internal` **wholesale**, met a DLL held by a process nothing was
stopping, and `/SUPPRESSMSGBOXES` answered the resulting file-in-use prompt with
**Abort** — exit code 5, half-deleted payload.

Confirmed on a clean disposable runner by the Windows Restart Manager, which
named the holder outright: pid 2720, `qdrant.exe`, holding its own image and all
three runtime DLLs. 2.7.0 and 3.0.1 were never affected because they run Qdrant
in-process; the boundary is that feature, not a coincidence of timing.

**Why nothing stopped it.** `installer.iss` declares no 64-bit architecture, so
Inno's Setup is 32-bit and its `Exec('powershell.exe', …)` resolves through
WOW64 to the **32-bit** host. In that host `Process.Path` and `Process.Modules`
return `$null` and `[]` for 64-bit processes — *silently*, with no exception. The
path-scoped sweep therefore found zero owned processes and the engine was
invisible. Ownership is now established out-of-process via `Win32_Process`,
which is bitness-independent.

### Upgrade safety

* **The installer can now refuse.** Quiescence is proved in `PrepareToInstall()`,
  which runs before any file operation. If an installation-owning process cannot
  be stopped, Setup exits **7** having written nothing, and the previous version
  keeps running. Exit 5 meant "your installation is now mixed"; exit 7 means
  "nothing was touched". Those were indistinguishable before.
* **One authoritative protocol** (`installer/quiesce.ps1`): detect, suspend the
  scheduled tasks (disable, not merely `/end` — a `/end` leaves the trigger
  armed), stop tray → supervisor → service children → the installation's own
  managed engine, identify anything still holding a file *by loaded module and
  not only by image name*, wait with a bounded budget, then **probe every
  `.exe`/`.dll`/`.pyd` for replaceability before the first write**.
* Scoping is preserved: a `qdrant.exe` outside this installation is never
  touched. `storage_backend = "external"` means a server you run, and killing it
  would be data loss in someone else's application.
* **Supported upgrade paths, each validated against a genuine packaged
  installer on a real machine in CI:** 2.7.0, 3.0.1, 3.3.0, 3.4.0, 3.5.0 → 3.5.1.

### Safety and recovery

* **A rebuild no longer loses edits.** Filesystem changes made while a rebuild
  runs were silently dropped — the "next tick picks it up" assumption is false,
  because the rebuild rewrites the state rows from its own scan. Changes are now
  captured durably and replayed after each project swaps, surviving a restart.
* **Recovery no longer requires restarting the service.** An interrupted rebuild
  is re-driven on a maintenance tick with bounded backoff, and `/health` reports
  the unresolved plan until it is genuinely resolved. No message anywhere now
  offers a restart as the remedy for a recoverable failure.
* **Destructive endpoints are gated.** Project reindex, project delete, shutdown,
  mode changes, dependency and ignore-rule mutation, rebuild and collection
  reclaim now pass through one authorization gate across the API, UI, CLI and
  both MCP paths. Writes are default-closed; local access alone is not treated
  as authorization.
* **Orphaned generation collections are reportable and reclaimable** — dry-run by
  default, automatic deletion off. Nothing is deleted for resembling a name.
* **Registry durability**: losing `registry.db` is detected rather than silently
  minting empty replacement collections, and an orphaned collection is
  re-adopted by UUID instead of replaced.
* **A profile lookup leaked a SQLite handle per request** on the refusal path —
  the `raise` captured the frame into the traceback, keeping the connection
  alive until the cyclic collector happened to run.

### Correctness

* **The Semantic Map no longer dies whole.** Vectors from different collections
  were stacked into one projection with no check that they shared a vector
  space: a differing dimension raised an uncaught `ValueError` → HTTP 500 and
  the entire map vanished, while a same-dimension/different-model mix silently
  produced a projection separating *encoders* rather than meaning. Collections
  are now checked for dimension, model, normalization, metric and vector type,
  and an incompatible one is excluded **with its reason** while the rest render.
* **A multi-project search no longer calls your own code a vendored
  dependency.** Result scope was derived from loop position, so every collection
  after the first was labelled `framework`, and internal `proj_<uuid>` store
  names leaked into user-facing output. Scope now comes from what the collection
  *is*. This also fixed MCP direct search reading **no collections at all** under
  the per-project layout.

### Known limitations

* **macOS Intel (x86_64) is best-effort.** No Intel artifact is built or
  published. The leg runs and reports pass/fail/unsupported but cannot block or
  delay a release.
* The MCP client-profile header is an identity claim on an unauthenticated
  localhost socket. It constrains a cooperating restricted client; it is not a
  defence against a hostile local process.
* Automatic reaping of orphaned generation collections ships **off** and has not
  been exercised against a live engine.
* `rag storage reap`, `rag recover`, the two new config keys and the `/health`
  `recovery` key are not yet in the wiki.

### Platform support

Windows, Linux x86_64 and macOS arm64 are first-class and release-blocking.
macOS Intel is best-effort, as above.

### The gates that would have caught the last two releases now execute

The evidence was a summary line nobody read as a defect:

```
2581 passed, 19 skipped
```

Ten of those nineteen were the two suites that mattered. `test_panel_e2e.py` —
the entire admin panel in a browser — is gated on `RAG_E2E_PANEL_URL`, and
Playwright was not a dependency of any extra, so even setting the variable by
hand produced an import-skip. `test_storage_managed_e2e.py` — the managed
engine against a real `qdrant` binary — is gated on `RAG_E2E_QDRANT`. There
were **zero** occurrences of `RAG_E2E` anywhere under `.github/workflows`. The
two code paths behind the v3.4 and v3.5.0 field incidents were validated by
nothing, and the workflow reported success while proving it.

A skip is not a failure, which is exactly the problem: a green run and a green
run with the interesting half missing look identical from outside.

* **`managed-qdrant-e2e`** fetches the pinned engine with the existing
  `scripts/fetch_qdrant.py` — checksum-verified against a digest committed
  here — and runs the managed lifecycle on Windows, Linux and macOS arm64.
* **`panel-e2e`** boots a real service on an isolated port and data directory,
  indexes two fixture projects into the per-project layout, and drives the
  panel with Chromium. Booting it *populated* is deliberate: the isolation test
  skips itself against an empty panel, and a job that green-lights while its
  isolation test excused itself is the defect, not the fix.
* **`transport-stress`** drives 20,000 requests against a real engine, past the
  16,384-wide ephemeral range that produced `[WinError 10048]`, and asserts on
  a **measurement** — distinct client-side ports, socket growth — not on the
  absence of a crash. It runs a negative control first: a client with
  keep-alive disabled (the v3.4 configuration) must trip the same threshold the
  real run has to clear, or the measurement has no discriminating power.
  Observed on Windows: control 1,743 distinct ports for 3,000 requests; the
  shipped pool 8 for 20,000. On all three platforms, because the failure was
  Windows-specific and the fix is shared code.
* **`winget-manifest`** runs `scripts/check_winget_hash.py` on tag pushes only,
  waiting for the installer `release.yml` is building from the same tag. It
  cannot run on a pre-release pull request, where the manifest cannot
  legitimately be correct yet.

### A skip in a release-blocking suite is now a build failure

`scripts/check_no_silent_skips.py` parses the JUnit report structurally — never
console output — and fails on four independent conditions, so no single edit
satisfies it by accident: every skip must be declared by node id **and** by the
reason it recorded; every required test must be present **and** passed; a suite
has a collected-case floor; and a skip excused as "it runs in the dedicated
job" is only valid if that job actually requires it. `tests/test_ci_gates.py`
proves every node id it names resolves to a real test, and drives each failure
mode against synthetic reports — a structural check that has never been shown
to fail is not evidence of anything.

Also: pytest markers are registered for the first time (`--strict-markers` is
now on, so an undeclared one is a collection error rather than a warning), a
coverage floor of 75% guards the Windows leg against a measured 76.73%, and
every job producing a JUnit report is required to check it.

---

## [3.5.0] — 2026-07-31

A rebuild could not fail without destroying data, and the product could not
tell you when it had. On the installed machine a full rebuild dropped all 15
collections, deleted the state DB, then died at project 14 of 15 on a single
transient socket error. One project lost 41,832 points and got nothing back;
another kept 1,442 of ~35,000 files and rendered as healthy. `/health` said
`degraded: false, issues: []` for the next twelve hours.

### The rebuild builds before it drops

Each project is its own unit: index into a staging collection, verify it, swap
the registry pointer, and only then drop the predecessor. Nothing a project is
serving is touched until its replacement is proven, so a failure leaves that
project exactly as it was. One project failing no longer decides anything for
the others, a run with any failure reports `completed_with_failures` instead of
green, and the failure marker survives the run rather than being cleared in a
`finally`.

The swap is a single `UPDATE` in the registry. Qdrant aliases were evaluated
and rejected: the embedded backend is the product default and implements them
as an in-memory dict with a deferred save, so they are least atomic exactly
where it matters most, and Qdrant has no rename.

### The transport kept a socket per request

The error that killed the rebuild was `WinError 10048`, and the arithmetic
never explained it — a few hundred upsert batches cannot exhaust a
16,384-port range. `qdrant-client` disables HTTP keep-alive for localhost, so
it was never batches: every request, including scrolls, counts and health
probes, opened a fresh TCP connection and closed it into TIME_WAIT. Explicit
`httpx.Limits` restore pooling and remove the mechanism. Retry with jittered
backoff covers the rest, on an explicit allow-list — a blanket retry hides
real failures more effectively than no retry at all. Retrying is safe because
chunk ids are deterministic, so a re-upserted batch overwrites the same ids.

### The Semantic Map shows every project

The map spent one global point budget in registry order and `break`-ed out of
the collection loop when it ran dry, so 13 of 15 projects received zero
queries while the footer asserted "385 files across 2 projects" as fact.
Sampling is now per project and per file, with a floor so no project is
squeezed out by being enumerated late, and every plotted file is positioned
from all of its chunks — previously 347 of 375 displayed files were placed
from an incomplete mean, so the map was wrong about position, not just
coverage. Collections that cannot be read are reported, and `?project=`
computes that project rather than filtering a sample that never contained it.

### The numbers say which question they answer

"14 projects" sat above a table of 15 and both were right: one counted
projects with indexed files, the other projects that exist. Now: configured,
enabled, indexed and searchable are separate, and `searchable` and `chunks`
stop being two labels for one number. Per-project status is a nine-word
vocabulary — `no_eligible_files`, `path_missing`, `failed`, `drifted` and the
rest — instead of `Not indexed yet` for four different causes with four
different remedies. Unknown renders as unknown; a collection the store cannot
count is never reported as zero.

### Also

- MCP `list_projects` in direct mode enumerated only the first collection.
- Job verification counted a collection that does not exist under
  `per_project`, so every purge raised "the vectors may still be present" on
  drops that had succeeded.
- `rag doctor` reported a healthy 15-collection install as broken.
- Dev-search and the code graph queried the legacy collection and returned
  `count: 0` for projects holding thousands of chunks.
- Two AST boundary tests now fail the build if a `break` abandons the
  remaining collections, or if the legacy collection setting is read outside
  the five modules justified in owning it.

### Deferred to a later release

Durable parent/child rebuild jobs with resume, federated multi-project search
in the UI, the `file_state` composite primary key, registry-loss recovery, and
the Linux arm64 managed-engine asset. The safety fixes above do not depend on
them.

---

## [3.4.0] — 2026-07-30

v3.3.0's fixes landed and the stalled machine did not recover. The engine
supervision state machine is real, wired into the packaged lifespan, and
reachable; the engine log is real; the client/server version window is enforced.
None of it was theatre. It simply guarded the wrong step.

**The failure enters one step earlier than the thing that was fixed.** At
20:41:33 the engine came up. At 20:41:33 the encoder began loading. At 20:41:34 a
DNS lookup for `huggingface.co` failed. At 20:41:35 uvicorn reported
`STARTUP_FAILURE` and the process exited 3 — and because the lifespan's teardown
lived *after* `yield` with nothing guarding it, the engine it had just spawned
was never stopped.

That orphan is the whole cascade. Its manifest still vouched for it, so every
later boot **reattached** instead of spawning: no child handle to wait on, and —
because `data_dir` was passed only to the spawn branch — no engine log for that
run either. v3.3.0 supervises a spawned engine well. It had never been asked to
supervise one it inherited.

### The engine is stopped by whatever ends startup, not only by shutdown

`lifespan` now wraps the whole startup sequence in `try`/`finally`, so a failure
anywhere in it runs the same teardown a clean shutdown runs. The startup
exception is also captured *where it is raised* (`app.startup_failure`), because
uvicorn converts a lifespan failure into `sys.exit(3)` and a `SystemExit` carries
no `__cause__` back to what actually broke.

### The encoder no longer needs the network to load a model that is already here

The installer ships a complete Hugging Face cache inside the bundle, and v3.3.0
constructed `SentenceTransformer` with a bare Hub repo id and no offline flag —
so the stack re-validated files it had already recorded as absent, on every
start. `Encoder` now resolves the local cache and loads with `local_files_only`
and `HF_HUB_OFFLINE`/`TRANSFORMERS_OFFLINE` set, reaching the Hub only on a
genuine, classified cache miss. A model that cannot be had raises
`ModelUnavailable` — a named failure, so a crash record can say `encoder` instead
of `SystemExit`.

The resolver also moved out of `run.py:main`. It was guarded by `sys.frozen` and
set an environment variable, so the *service* found the bundled model while the
MCP server and the CLI — different processes of the same installation — did not.

### `last_crash.json` names the cause

Added alongside the existing keys (the shipped crash banner reads those, so
nothing was renamed): `cause_chain`, `root_cause`, `subsystem`, `engine`,
`migration`, `logs`, `version`. A startup killed by DNS is now diagnosable from
the crash record alone, without correlating adjacent WARNING lines by hand.

### One engine log file per engine, with the boundaries marked

`qdrant.log` was already opened in append mode — the previous report's
"truncate mode" was wrong, and rotation *preserves* the old content as
`qdrant.log.1`. The real gaps were that rotation only triggered past 10 MB, so
two engines' output interleaved in one file with nothing marking the boundary,
and that nothing recorded the exit at all in the file you would actually read.

Now: every start rolls a non-empty log aside (5 generations), the service writes
an `=== ragtools engine-start … ===` banner with pid/exe/storage/ports, and an
observed exit writes `=== ragtools engine-exit … exit_code=… ===`. A reattached
engine reports where its output goes instead of `log_path: null`.

### A restart that reattaches no longer stops the watcher

`_handle_death` returned `proc is not None`, so a restart that reattached told
the caller to stop watching — reopening the exact v3.2.0 hole on the recovery
path. It now keeps watching by pid, and when there is genuinely neither a handle
nor a pid it says the engine is **unsupervised** rather than spinning on nothing.

### The migration reconciles instead of trusting what it wrote down

The stalled machine held one unit marked `done` beside 25 collections holding
zero points, and 24 units blocked for a reason that had stopped being true hours
earlier. Nothing ever re-examined either claim.

`relayout.reconcile()` runs before every resume: it counts what each unit's
collection actually holds and makes the record agree. A count is evidence and a
status is a claim — except when the count could not be taken, which demotes
nothing, because "I could not ask" must never read as "there is nothing there".
Verified work is preserved. A blocked unit whose blocker has lifted becomes
runnable and its stale reason is cleared. The plan store is backed up first, the
same plan is continued, and nothing is deleted.

### `done` now means something

Two paths could mark a unit complete having written nothing. Framework units
recorded `points_after = 0` as a **literal** — never counted. And `validate`
objected only to `before > 0 and after == 0`, so any unit the inventory captured
at zero (every framework corpus, and every project configured but never indexed)
passed with an empty collection.

A zero must now explain itself, and `classify_empty` decides from the **source**
rather than from the store — the store's emptiness is the thing being explained,
so it cannot also be the explanation.

The dispositions are deliberately not uniform, because holding the plan open
holds **every** search off:

* **No indexable files** — `done`, reason recorded. Legitimately empty.
* **Path missing** — `done`, reason recorded. This is a *configuration* problem,
  already warned on every boot and shown on the projects page. Calling it a
  failure would let one moved folder disable retrieval for every other project,
  permanently once its attempts ran out — the v3.1.0 disproportion in a new
  costume. If the project held points before the migration, `validate` still
  refuses and the old index is **kept**.
* **Files on disk, collection empty** — `failed`, and it does block. Nothing
  about the configuration explains it, so the conservative answer is the right
  one, and `rag upgrade --resume` is the documented way back.

Framework corpora are counted like anything else. And a unit the reconciler
resets gets a fresh attempt budget: `units_to_do` skips anything whose attempts
have run out, so a reset that kept its spent count would be pending and
permanently unofferable — a plan that can never finish, with nothing saying why.

### Something owns unblocking

`build_default_tasks` had four entries and none touched the migration — the
storage probe raised while storage was down and did nothing when it came back. A
`migration-recovery` task now re-tests a persisted block every five minutes,
skipping while an index holds the mutex. Engine recovery resumes whenever a plan
is stalled rather than only after an automatic restart counter, and
`resume_migration` refuses to start a second worker on top of a running one.

### Domain conditions are HTTP a caller can act on

`/api/search` returned `500 {"detail": "Internal Server Error"}` during a
migration — the service understood the situation completely, raised a
purpose-built `MigrationInProgress` carrying a full progress report, and let it
fall through to the blanket handler. The same condition was already handled
correctly one interface over, in the MCP server.

Handlers are now registered per exception type: `MigrationInProgress` → **409**
with plan/done/total/blocked and a remediation, `OperationRefused` → **409**,
`StorageWentAway` → **503** with `Retry-After`, `ModelUnavailable` → **503**. The
recorded block reason is reported as `blocked_reason_recorded`, because a
two-hour-old `WinError 10061` is a historical record, not current state.

### The dashboard stops reporting an index that does not exist

`points_count` (live) and `total_chunks` (historical, from the state DB) were
merged into one flat dict with no stated relationship, and the dashboard rendered
the historical one — so a machine whose every collection held zero points
advertised "6,546 files · 91,516 chunks". Status now carries `live_points`,
`historical_chunks`, `historical_files`, `historical_as_of`, `migration`,
`index_activity`, and an `index_availability` verdict
(`ready` · `empty` · `rebuilding` · `blocked` · `partial_unavailable` ·
`stale_searchable` · `storage_unavailable`).

`index_activity()` — phase, done, total, and seconds since the last progress tick
— existed in v3.3.0 and its only consumer was the job handler. It is the one
signal that answers "is the rebuild alive or stuck", and it is now on status.

### `winotify` is actually in the bundle

It was declared only in the optional `notifications` extra, which the release
build never installed (`pip install -e ".[dev,build,tray]"`). So the packaged app
raised `No module named 'winotify'` and every toast degraded to log-only — the
crash notification for a dead service never reached the desktop. The extra is now
installed and the module named explicitly in `rag.spec`, gated to Windows.

### Gates

`tests/test_v340_recovery.py` — 32 tests. The negative control was run in a
detached worktree at `v3.3.0`: of the 28 that existed at that point, **27 failed
there**, which is what makes them gates rather than decoration. The 28th is
labelled in its own docstring as *not* a gate — it passes on both, and exists
only to stop the new `return True` becoming unconditional. Four tests were added
after that run (the v3.3.0 plan-store schema upgrade, the crash-context
snapshot, the resume route, and the dashboard fragment) and each names in its
docstring the v3.3.0 behaviour it pins.

Beyond the unit level, the recovery was **executed**: a stalled plan
(`done=1, blocked=2`, stale block reason) driven through the real service with a
real encoder and a real store reached 3/3 done, plan `complete`, `/health: ready`,
and `/api/search` 200 with a live result. A second boot did not repeat the
migration; the rollback store survived; the plan store was backed up first.

Full suite: **2251 passed, 15 skipped**.

---

## [3.3.0] — 2026-07-29

v3.2.0 fixed how the managed engine is *adopted*. It did not give the engine an
owner. A class named `QdrantSupervisor` supervised nothing after startup: its
handle was assigned once at `app.py:192` and next read at `app.py:252` — the
shutdown branch. In between, the engine could die, and did.

**Twice, on two machines, under opposite workloads.** One died four minutes into
a 25-collection migration. The other died after seven and a quarter hours of
essentially idle polling — found live on the development machine during the
investigation into the first. Both times the service carried on answering
`/health` while every storage operation failed. Nothing logged the exit, nothing
restarted the engine, and nothing told the user.

Load was not the trigger. What both machines shared was a windowed launcher and
an engine that had been given nowhere to write.

### The engine had nowhere to write — and it was worse than nowhere

`QdrantSupervisor.start()` called `subprocess.Popen(cmd)` with no `stdout=`, so
the child inherited the parent's handles. Under `ragw.exe` — a GUI-subsystem
build with no console — the parent *has* no standard handles, so CPython creates
an anonymous pipe, hands the child the write end, and closes the read end
immediately (`subprocess.Popen._get_handles`).

The engine therefore held a write handle to a pipe with **no reader**. Measured,
not assumed: a child in that position gets `ERROR_BROKEN_PIPE` — *"The process
tried to write to a nonexistent pipe."* Not a discarded write. A **failing**
write, on every log line, for the entire life of the process.

That is why no post-mortem was possible, and it is why this release ships the
logging before the restart loop: a bounded restart around an unexplained crash
would only have converted a silent death into a silent recovery.

- Engine `stdout`/`stderr` now go to `data/logs/qdrant.log` (10 MB × 3, rotated
  at start — the writer is a child holding the handle, so rotating mid-run is how
  a log silently stops).
- A log that cannot be opened degrades to `DEVNULL` and is reported on `/health`
  as `engine_log_unavailable`. It **never** falls back to inheritance.
- `qdrant.exe` is a CONSOLE-subsystem image; it is now spawned with
  `CREATE_NO_WINDOW`, the same stray-console fix already applied to the launcher
  — and explicitly **not** `DETACHED_PROCESS`, which would silently break the
  `proc.wait()` the whole supervision fix rests on.
- That console decision goes through a new `PlatformAdapter.child_process_flags()`
  rather than a `sys.platform` test in the storage module. The first draft asked
  `sys.platform` directly and this repository's own AST sweep refused it, which
  is exactly what that test is for.

Verified against the real shipped binary, not a spawn double: `qdrant.exe`
1.15.5 (build `48203e41`) started through the new supervisor writes 1,823 bytes
of banner, version and INFO lines into `qdrant.log`.

### The death silenced the log instead of announcing it

The reported "ten-minute gap" before the failure was not a gap around the death —
it was the death. `storage_reachable()` catches every exception and returns
`(False, detail)` without logging, and `httpx` only logs on a *response*. When
the engine stopped answering, every routine log producer stopped producing.
Confirmed on the second machine, whose `service.log` simply ends at a `200 OK`.

### `EngineLifecycle` — one owner, whole life

New `service/engine_lifecycle.py` owns the child from spawn to exit:

- **Death is observed, not inferred.** A waiter thread blocks in `proc.wait()`,
  so the exit code arrives the instant it exists. Polling a socket tells you the
  engine is unreachable; waiting on the child tells you it is *gone*.
- **Intent is recorded before it is acted on.** `request_stop()` sets the
  stopping flag *first*, then signals. Reverse that ordering and shutting the
  service down starts a restart storm.
- **The manifest is invalidated the moment the child is seen to exit**, closing
  the window in which a dead pid is still vouched for.
- **Restarts are bounded and the bound is loud** — 3 attempts, 2/15/60 s backoff,
  then `restart_exhausted` as a reported state.
- A running migration is **parked durably** on death and **resumed** on recovery.
- States (`starting`/`ready`/`unhealthy`/`crashed`/`restarting`/
  `restart_exhausted`/`stopping`/`stopped`) surface on `/health` under `engine`.

### A skipped migration unit was recorded as rebuilt

`run_full_index` takes the index mutex **non-blocking** and returns
`{"busy": True}` when another run holds it — a watcher tick is enough.
`relayout.run_pending` discarded that return value and marked the unit `DONE`
having indexed it zero times.

Harmless while `validate` gated completion. **Not** harmless after v3.2.0
separated `units_all_done` from `validate`: the plan now finalises, search comes
back on, and the missing project answers "no matches" in the ordinary reassuring
shape — the exact outcome `relayout`'s own docstring exists to prevent.

### Four doors to a destructive operation, no guard on any of them

The rebuild that produced the 500 began by taking a backup and dropping
collections while `/health` was *already* reporting `storage_unreachable`.

New `service/destructive.py` is one gate consulted by all four entry points
(`/ui/rebuild`, `POST /api/rebuild`, `rag rebuild`, the job worker). It refuses
when storage is unreachable, a migration is active, an index is running, or
another destructive operation holds the lock — and it refuses **before anything
mutates**, including before the backup.

- `POST /api/rebuild` → **409 Conflict** with a structured body, never 500.
- `/ui/rebuild` → an error fragment (htmx does not swap a 4xx, and a refusal the
  user cannot see is worse than one they can).
- CLI → categorised exit code; MCP/job → structured error.

### Rebuild ordering, and an exclusion that was never there

- `rebuild()` now holds `_index_mutex`, not just `self._lock`. Those are
  *different* primitives, and `run_full_index` holds `self._lock` only per
  30-file window — so a rebuild could drop every collection and delete the state
  DB underneath a running migration, which would then recreate the state DB and
  write into freshly emptied collections.
- The state DB is deleted **only after every collection is proven to exist**.
  "`recreate_collection` did not raise" is a weaker claim than "the collection is
  there", and the backup covers the state DB — it does not cover vectors.
- A `rebuild-intent.json` marker makes an interrupted rebuild visible
  (`rebuild_interrupted` on `/health`) instead of leaving an unexplained empty
  index.

### `/api/status` took 62 seconds and reported a confident lie

Measured against a dead engine with 25 collections: **62.11 s**, all of it
holding the owner lock, because `_count_points` makes two failing round-trips per
collection. One dashboard poll stalled every search, index and rebuild for a
minute — and the dashboard polls this.

It also reported `points_count: 0` with `stale: false`, beside a state DB saying
145,906 chunks. Status now short-circuits on a cached reachability check and
reports `points_count: null` — unknown and zero lead to opposite conclusions and
must not render identically.

### The remedy the product advertised could not run

`/health` returned `"retry": "rag upgrade --resume"` unconditionally. On a
managed installation that command fails in **both** states: it refuses while the
service is up ("the service owns the store"), and with the service down the
engine is down too, so `ManagedBackend(storage_url=None)` raises —
`storage_url` is set in-process at startup and never persisted.

- New `POST /api/migration/resume` (202); the service owns the engine, so the
  service does the resume.
- `rag upgrade --resume` **forwards** to it instead of dead-ending.
- The retry string is now computed for the installation it is printed on.
- `rag rebuild`'s offline branch refuses on a managed install rather than
  deleting `qdrant_path` — which on those machines is the *pre-migration index
  kept for rollback*, while the live engine's collections go untouched.

### The maintenance table had thirteen passing tests and had never run

`MaintenanceScheduler` and `build_default_tasks` were referenced from nowhere in
`src/`. Full coverage, zero executions. And `_storage_probe` called
`storage_reachable()` and discarded the boolean — since that method never raises,
the task recorded success while the store was dead. Both fixed: the scheduler is
started by the service, and the probe raises.

### The version pair is now a gate, not a coincidence

v3.2.0 shipped `qdrant-client 1.18.0` against `qdrant 1.15.5` — three minors
apart, warning on every startup. Nobody mistyped anything: the two halves were
pinned by *different mechanisms*. The server is a source constant; the client was
`>=1.12.0` with no upper bound, resolved fresh at build time. The developer
machine that never re-resolved sat on 1.17.1 and saw nothing.

- `qdrant-client>=1.14.0,<1.17.0` — bounded against the engine we ship.
- `psutil>=5.9.0` **declared**. Two of the four ownership proofs silently do not
  exist without it, and it was absent from the v3.2.0 bundle — so whether a
  security boundary held depended on whether an undeclared package happened to be
  in the build venv.
- `scripts/check_qdrant_compat.py` fails the build, on all three platforms,
  before packaging — and rejects an unbounded requirement on principle, not only
  a bad resolution.

### Also

- Indexing now stops at the next progress boundary when storage goes away
  (`StorageWentAway`), instead of scanning, chunking and embedding a project
  whose every write will be refused.
- `rebuild()` stamps index identity, which `_run_full_index_inner` never did.

---

## [3.2.0] — 2026-07-29

Every fix here comes from one incident on one machine, and eight of the nine
defects share a single ancestor: **the product decided who owned things by
looking at a port, a name, or a count, instead of at evidence it had recorded
itself.**

### The engine you are talking to must be the engine you started

`QdrantSupervisor.wait_ready()` polled `/readyz` and accepted any 200. It never
looked at the child it had spawned. So when two RAG Tools services ran on one
machine — both targeting the same hardcoded port 21500 — the second service's
engine failed to bind, its child exited, and the service then polled the *first*
instance's engine, got 200, matched the pinned version (both ship 1.15.5, so the
version discriminates nothing) and wrote its collections into a store it did not
own.

The product already held the rule this broke. `service/identity.py` states it
for the service layer: *"a port is deliberately not among them — a port number
alone is never trusted."* It was never applied to the engine. Now it is:

* **the spawned child's liveness is checked first, every poll** — an exited
  child is a hard failure, reported as a port conflict rather than a timeout,
  because the operator needs to know a rival engine is running;
* **each installation generates its own Qdrant API key**, written into the
  generated server config and presented by the client, so another installation's
  engine rejects us outright — adoption becomes impossible rather than unlikely,
  and a *foreign* Qdrant holding the port is refused too;
* **an occupied port is resolved before anything is spawned**, from an ownership
  manifest (`qdrant-owner.json`: instance id, pid, executable, storage path,
  ports, start time) — reattach when our own record vouches for the listener,
  refuse otherwise. A refusal before the spawn is also what makes "a failed
  secondary cannot kill the canonical engine" true by construction;
* **nothing is terminated that the manifest does not vouch for**, and shutdown
  now names what it stopped. The old line logged `Managed Qdrant stopped` with
  no pid, port or image, so the one event worth tracing left no evidence.

### Ports are configuration, not a constant

`qdrant_http_port` / `qdrant_grpc_port` / `instance_id` are settable. They were
reachable only through environment variables nothing set, which is why every
managed instance on a machine targeted the same port while writing to a
different storage directory — the ports collided, the data directories did not,
and the loser wrote into the winner's store.

One canonical managed instance per machine stays the supported model. A
deliberate secondary is permitted only when it declares itself twice —
non-default ports **and** an explicit `instance_id`. Dev, CI, sandbox tests and
recovery tooling need this; either half alone is an accident waiting to be
adopted.

### Delete only what you can prove you made

`obsolete_collections()` computed `existing - current`: every collection on the
server this installation's registry did not recognise. On a shared engine that
set is *the other installation's entire index*, and the caller deletes what it
returns. The canonical index survived the incident only because validation never
passed, so the destructive step was never reached — the safety came from an
unrelated bug.

It is now an **allow-list**: the configured shared collection, the registry's
project collections (archived included), and the framework registry's corpora.
Anything else is reported by name and left alone, because a `proj_<uuid>` with
no registry row is indistinguishable from another installation's live project.
`rag storage reclaim` uses the same rule.

### A rebuild that cannot write must not keep embedding

The observed loop: an entire project re-embedded, a write to an unreachable
Qdrant, a failure, and around again — at real CPU cost, with search unavailable,
converging on nothing. `units_to_do` returned everything that was not `done`
(including `failed`), `run_pending` runs on every service start, and Task
Scheduler restarts the service on failure.

* **storage is preflighted before any expensive work** — one round-trip instead
  of a full scan, chunk and embed that gets discarded;
* **`blocked` is now a state of its own**, distinct from `failed`, so "try again
  when storage returns" and "this will never work" stop being the same record.
  Blocked units consume no attempts — an outage is not the project's fault;
* **automatic retries are bounded** (3 attempts, exponential backoff) and
  exhausted units are *named in the log*, never silently capped;
* **`rag upgrade --resume` restores the budget** — a person who has fixed the
  cause is not a machine in a loop.

### The installer stops guessing why

`VerifyInstallation` reduced eleven checks to one bit and printed a fixed
sentence for every non-zero exit: *"a process from the previous version was
still running… some files were skipped… restart Windows, then run this installer
again."* Five of those checks fail for **runtime** reasons on a machine whose
files are byte-perfect — so a storage outage, or a rebuild that was merely still
running, told the user to reboot and reinstall over a healthy migration.

`rag selfcheck` now exits with a **category** (1 integrity, 2 runtime,
3 migrating, 4 warning) and gains `--json`. The installer only chooses words:

* **integrity** keeps the file-replacement message — it was never wrong, only
  wrongly applied to everything else;
* **migrating** is an *information* dialog saying the install succeeded and the
  rebuild continues on its own;
* **runtime** names the likely cause and says plainly that reinstalling will not
  help.

`rag selfcheck` also gained the remedy for a stopped rebuild, which had no
branch at all.

### `rag selfcheck` could not see the autostart it was checking

It reported `[SKIP] autostart targets — no autostart registered` on machines
where `\RAGTools\Service` and `\RAGTools\Tray` were both registered and correct.
`find_autostart` ran `schtasks /query /tn <task>` with no format flags — output
that does not contain the command at all — and the parser looked for a line with
both a backslash and `.exe`. Zero lines matched; the TaskName column carries the
leaf name with no backslash either.

Worse than the wrong message: a task pointing at the **previous install
directory** produced the same empty string and the same reassuring skip, so the
one check whose job is to catch "this machine reverts to the old build at the
next logon" could not fail. It had never verified a target on any real Windows
machine.

Fixed on both sides — the query asks for `/fo LIST /v`, the parser reads
`Task To Run:` (drive-letter colon and localised labels included), and a
registration whose target cannot be read is now a **finding**, not an
uncounted skip. The unit fixtures are real `schtasks` output; the previous ones
fed the parser `CommandResult(0, "", "")`, which is exactly the input that
produces the bug.

### Client project scope is enforced where searches actually happen

`require_capability` checked the tool *name*; nothing checked the tool's
*scope*. The only production-shaped `authorize_projects` call lived in
`retrieval/router.py`, which has no production importer. Meanwhile
`search_knowledge_base` passed the caller's project straight through, and its
own docstring promises "pass neither → search ALL indexed content".

A profile scoped to one client's projects could therefore omit the argument and
read the whole machine. Now every direct-mode retrieval entry point
(`search_knowledge_base`, `search_project_context`, `find_definition`) resolves
an authorized scope first:

* the **owner default is unchanged** — no profile, no project argument, still
  searches everything;
* a **scoped client with no argument narrows to its own projects** instead of
  widening to all;
* a **foreign project is refused**, not silently dropped into an empty scope.

This is the prerequisite for replacing a per-client sidecar service with a
client profile on the one canonical service.

### Direct-mode MCP no longer answers from a half-built index

`guard_ready` lives in `QdrantOwner.search`, which the proxy path reaches and
the direct path does not — it builds its own `Searcher`. So during a layout
rebuild, an MCP client talking to the store directly got the ordinary "no
matches" shape from an index that had not been built yet: wrong, and completely
convincing.

### The migration could never finish, so search stayed off forever

The most user-visible defect in this release, and it was found on a real
installed machine rather than in CI.

`_points_for_project` called `owner.router.collection_for(project_id)`.
`CollectionRouter` has no such method — it is `write_collection` — so every call
raised `AttributeError`, a bare `except Exception` swallowed it, and every unit
recorded `points_after = 0`.

`validate` then read that as *"held 41,832 points before the migration and none
after"*, project after project. It refused, `finalize` never ran, the plan
stayed `running`, and `guard_ready` therefore raised on **every query for the
rest of that machine's life**. The observed machine had rebuilt its index
perfectly — 15 collections, 147,105 points, all present and correct on the
managed engine — and answered `migration/reindex in progress` to everything.

Three faults, all fixed:

* the method name was wrong, and no test exercised that call with a real router;
* returning `0` for *"I could not count"* made a programming error
  indistinguishable from total data loss. A failed count is now
  `POINTS_UNKNOWN`, logged loudly, and never invented;
* **one gate answered two questions.** "Is the rebuild finished?" decides
  whether search works. "Is it verified?" decides whether the OLD index may be
  deleted. Being wrong about the first disables the product; being wrong about
  the second destroys data. They are now separate, so a diagnostic failure keeps
  the previous index — and says so — without holding the product hostage.

The one thing that did go right: because validation refused, `_retire_old_storage`
never ran, so no data was lost anywhere.

### A shutdown race that crashed the interpreter

Found by this release's own Linux build, which died with `Fatal Python error:
Segmentation fault` rather than a test failure.

`RuntimeStore.close()` was the only method on the class that did not take
`self._lock` — twelve others hold it across their `self.conn` calls. So closing
could free the sqlite3 connection underneath a C-level `execute` running in
another thread. The watcher is a daemon thread that logs activity continuously,
and `lifespan` started it but never stopped it, so it wrote into the store
throughout teardown.

`close()` now takes the lock and marks the store closed — a write arriving
afterwards is a no-op, because the watcher does not stop just because we decided
to shut down. And the watcher is stopped before the store it writes to, on
*both* of `lifespan`'s shutdown paths; only one of them was ever going to be
remembered, and the forgotten one is the branch every service test takes.

### Compatibility

No config schema change, no collection renaming, no re-index. The new keys are
optional and default to the previous values. A normal single-instance v3.1.0
machine sees no behavioural change; a machine with a stray second managed
instance now degrades that instance to embedded and says why, instead of letting
it write into the canonical store.

---

## [3.1.0] — 2026-07-28

### The migration this release performs

An installation upgraded from v2 has no `storage_backend` and no
`collection_strategy` — because those keys did not exist when its config was
written, not because anyone chose the values they imply. This release treats
that absence as a **legacy default to migrate**, not a decision to preserve:

* implicit legacy defaults become **`managed + per_project`**, the recommended
  v3 architecture (falling back to `embedded` where the packaged engine cannot
  run, with the reason recorded rather than inferred);
* an **explicit** value is a decision and is preserved — including an explicit
  `embedded` or `shared`, and everything describing an external server: url,
  credentials, ports;
* `[migration].adopted` records which values the migration chose, because
  absence is readable exactly once — after the write, nothing can distinguish a
  value the product picked from one the user did.

**This is a destructive index transition and it takes hours on a real corpus.**
The old shared index is retired and every project and framework corpus is
rebuilt under the new layout. While that runs:

* `/health` reports `status: "migrating"` with per-unit counts, named failures
  and a retry path — it does **not** claim readiness;
* searches raise rather than returning an empty result. An empty answer from a
  half-built index is indistinguishable from "your query matched nothing", at
  the exact moment the content genuinely is not there;
* a restart resumes: progress is per project and per framework, committed as
  each finishes, so completed work is never repeated and failed work is never
  skipped;
* completion is **validated** before the old storage is deleted — a unit that
  held points before and holds none after fails validation;
* `rag upgrade --resume` retries only what is incomplete.

**The managed engine now actually ships.** No previous release packaged a Qdrant
binary, so `managed` was a mode the product could describe and never enter —
every attempt fell back to embedded, correctly reporting a reason nobody read.
The pinned 1.15.5 engine is fetched per platform against checksums committed to
the repository, and the build fails if it is absent.



Activates the v3 architecture and makes the Windows upgrade path provable.

The headline defect is that **the v2→v3 configuration migration had never run.**
`migrate_config()` shipped in 3.0.0, was correct, and was fully unit-tested —
and every reference to it outside its own tests was a re-export. So an
installation upgraded to v3 kept a v2 configuration, the runtime fell back to v2
code defaults, and per-project collections, managed storage and framework
corpora stayed unreachable behind a file nothing rewrote. A clean v3 install
landed in the same place, so this was never only an upgrade defect.

Fixing that alone would not have held: the configuration writers actively undid
it. `_save_projects_to_toml` wrote `version = 2` unconditionally from sixteen
production call sites — every project add, edit, mode change, ignore rule and
dependency change, from CLI, admin panel and MCP alike — so a migrated config
was demoted by the user's next edit and re-migrated on the following boot,
forever.

**3.0.2 was never released; its changes are included here.**

### Added
- **`rag storage`** — `show`, `backend` and `strategy`. The storage engine and
  collection layout were readable everywhere and settable nowhere: no CLI
  command, no field on the config API, no control in the admin panel. The v3
  architecture could be described but not chosen, and the scale warning
  recommended moving to server mode — something the installed product had no
  way to do. Both setters run preflight, state the re-index cost and require
  confirmation.
- **`rag selfcheck`** — verifies the *installation*, not the executable: its
  version, the `ragw.exe` sibling, the uninstall registry entry, that no owned
  process runs from outside the install directory, that every autostart
  registration targets it, and that a responding service reports this version.
  Exits non-zero so a caller can refuse to claim success. The installer runs it
  at `ssDone` and reports a mixed state rather than success.
- **`/health` reports the configuration state** (`config_version`,
  `config_state`) and flags `config_migration_failed`, so "am I actually running
  a v3 configuration?" is answerable without reading the file.
- **A real upgrade regression test from BOTH 2.7.0 and 3.0.1.** The 2.7.0 leg
  cannot fail: its tasks target `rag.exe`, which even the old single-image kill
  handled. 3.0.1 points both tasks at `ragw.exe` — the state a field machine is
  now in — and only that leg proves the fix.
- **The real uninstaller is finally exercised.** Every previous uninstall check
  tested something else: a `pip uninstall` from a sandbox venv, and elsewhere a
  fake `unins000.exe` containing the two bytes `MZ`. `verify_real_uninstall.py`
  runs the actual Inno uninstaller and sweeps with the upgrade's own detection.

### Fixed
- **Configuration migration runs, once, before anything resolves storage.**
  `QdrantOwner.__init__` opens the store and creates collections while
  constructing itself, so the seam is before `Settings()` is read, not after.
  Idempotent, atomic, backed up, lock-protected against concurrent starts, and
  degrades loudly instead of refusing to boot.
- **No production writer can lower the schema version.** One definition of
  `CONFIG_VERSION`; writers preserve what the file declares and never invent
  one.
- **The scale warning describes the risk that exists.** It was computed from the
  *total* across collections — the wrong arithmetic the moment there is more
  than one, and a guaranteed false alarm under the per-project layout that fixes
  the problem. It now reports the largest single collection, names it, respects
  the engine's real capabilities in `rag doctor` and `/api/system-health`, and
  only recommends actions the product can perform.
- **One unreadable path no longer stops indexing for every project.** A junction
  the OS refused to describe (`WinError 448`) raised out of the scan, past a
  per-project loop with no handler, into the single blanket `except` around the
  whole startup sync — where it was logged as "non-fatal" while indexing stopped
  for all projects on every boot. Refusals are now skipped, counted and
  reported, and a project that cannot be scanned costs only itself.
- **Junction loops no longer multiply the index.** `rglob` follows reparse
  points; a self-referential junction produced 23 copies of one file, bounded
  only by the path-length limit. Files are de-duplicated by filesystem identity.
- **The installer stops every image it owns — and only the ones it owns.**
  `ForceKillRagProcesses()` killed `rag.exe` alone, while 3.0.1 had moved both
  tasks to `ragw.exe`, so the processes an upgrade most needs to stop were the
  ones it left alone. It now covers `rag.exe`, `ragw.exe` and `qdrant.exe`, and
  matches by **executable path** rather than image name: `/IM qdrant.exe` would
  kill an `external` backend the user runs themselves, or another product's
  binary of the same common name.
- **Scheduled tasks are ended before processes are killed**, so `RestartOnFailure`
  cannot start a replacement between the kill and the copy.
- **Nothing in the upgrade path waits forever.** The pre-install graceful stop
  runs the *previous* release's binary, whose behaviour this installer cannot
  control; unbounded, one that never returns stopped the upgrade before a single
  file was touched, silently. All such calls are now time-limited, and the
  installer writes an Inno log that CI dumps on timeout. Measured effect: an
  upgrade that ran 40 minutes and timed out now completes in 23 seconds.
- **Windows RestartManager no longer cancels the upgrade it was meant to help
  (`CloseApplications=no`).** RM enumerates open files *before* the installer's
  pre-install phase and shuts them down *after* it, so it acts on a list as
  stale as that phase is long. Anything it then fails to close — including a
  process the installer had already stopped correctly — raises an
  Abort/Retry/Ignore box, and `/SUPPRESSMSGBOXES` answers with the **default**,
  which is Abort. From Inno's own log:

  ```
  Shutting down applications using our files.
  Some applications could not be shut down.
  Defaulting to Abort for suppressed message box (Abort/Retry/Ignore)
  User canceled the installation process.
  ```

  So a silent upgrade was refused, rolled back, and exited 5 — not because
  anything was wrong, but because two mechanisms were closing the same
  processes and the loser cancelled the install. RM predates this installer
  having a kill of its own; it has one now, scoped by executable path, which
  runs before `[InstallDelete]` and `[Files]` and **verifies its own result**
  (kill, wait, re-scan, up to three rounds) rather than assuming a stop request
  was honoured.

### Note on the reported incident — corrected
The 3.0.2 notes stated that the reported v3.0.1 upgrade failure "did not occur".
**That was wrong, and it was wrong because it described the wrong machine.** The
evidence cited (an unchanged `unins000.dat`, no `3.0.x` in the service log, no
`ragw.exe`) was accurate for the development machine, where 3.0.1 was indeed
never installed. The report came from a different machine sharing the same
workspace over Syncthing. On that machine 3.0.1 installed **successfully** — a
matching installer hash, a fully replaced `_internal`, correct registry and
`/health`, in three minutes. The storage alert it showed was not an install
failure at all; it was the correct behaviour of a v2 configuration that nothing
had migrated, which is the defect this release fixes.

**Artifacts remain unsigned.** Signing is still open and is the highest-value
remaining work.

---

## [3.0.1] — 2026-07-27

Fixes four defects found by installing 3.0.0 over 2.7.0 on a real machine.
**Three of the four are reachable only on the upgrade path**, which is why a
release with three green clean installs shipped a service that could not start.

Upgrading from 3.0.0 needs no special steps. If 3.0.0 left you with a service
that crash-loops on `ImportError: safetensors>=0.8.0 is required`, this release
is the fix — the installer now removes the stale payload rather than layering
on top of it.

### Fixed
- **The installer no longer inherits the previous bundle's payload.** It
  extracted the new `_internal` over the old one without removing it, so package
  manifests accumulated across releases — 86 `.dist-info` directories, 27
  packages carrying more than one version. `importlib.metadata` returns the
  first normalized-name match, and `0.7.0` sorts before `0.8.0`, so a stale
  `safetensors-0.7.0.dist-info` beside the correct 0.8.0 made `transformers`
  fail its import-time version guard. The service crashed 76 times and the
  supervisor stopped respawning it. Not user-recoverable: the bundle is
  self-contained, so the `pip install -U` the error message recommends could
  never have helped.
- **Autostart no longer opens a console window at login.** `rag.exe` is a
  console-subsystem image and Task Scheduler creates the process itself, so
  Windows gave it a console — two terminal windows on the desktop at every
  login, one streaming uvicorn logs, and closing it killed the service.
  `CREATE_NO_WINDOW` does not apply: it is a `subprocess.Popen` flag governing
  processes ragtools spawns, and no task-XML setting suppresses a console. The
  bundle now ships `ragw.exe`, a GUI-subsystem sibling — the
  `python.exe`/`pythonw.exe` pattern — and both registrations point at it.
- **Uninstalling can no longer destroy a configuration it failed to preserve.**
  Choosing to delete user data removed `config.toml` along with the index, with
  no backup and nothing in the Recycle Bin. The index costs hours to rebuild;
  the project list, ignore rules and per-project modes cannot be rebuilt at all.
  The configuration is now copied to a timestamped directory outside the data
  root before anything is deleted, the prompt separates what is replaceable from
  what is not, and a backup that fails cancels the deletion.
- **`rag index` no longer reports a healthy indexing run as a stuck one.** A
  queued job waited a fixed 900 s for the index lock and then asserted that
  "another indexing run is stuck", with no evidence. During a startup sync of 25
  projects that run was perfectly healthy and simply slower. Waiting now ends on
  *silence* rather than elapsed time: the running index publishes a heartbeat,
  a job waits as long as that heartbeat keeps moving, and the error says which
  rule fired and what was measured.
- **The post-install tray launch no longer depends on a file v3 deletes.** It
  invoked `RAGTools-Tray.vbs` from the Startup folder — written by v2 and removed
  by v3's upgrade — so on a fresh install it launched nothing and the tray icon
  did not appear until the next login.

### Added
- `scripts/verify_bundle.py` — asserts properties of the **built** bundle:
  that `ragw.exe` is genuinely GUI-subsystem (read from the PE header), that
  `rag.exe` is still console-subsystem, and that no distribution in `_internal`
  ships two versions. Run by `release-validation.yml`. Both fixed defects were
  invisible to the source suite, and 3.0.0 shipped four artifacts that passed
  every name and size check.
- `tests/test_installer_contract.py` — the two Inno Setup invariants as
  structural assertions. Seven of its nine checks fail against 3.0.0.

---

## [3.0.0] — 2026-07-26

**Upgrading rebuilds your search index.** Projects, configuration and source
files are preserved; the vector store is not convertible. See
`docs/release/UPGRADE.md`.

### Added
- **Managed Qdrant** (pinned 1.15.5, no Docker), supervised by the product with
  a `/readyz` gate and version verification. Search at 89k points went from
  ~2.1 s to 39–54 ms, and the local-mode scale warning no longer applies.
- **One collection per project** (`proj_<uuid>`, survives rename and move).
  Cross-project isolation is a boundary rather than a payload filter.
- **Shared dependencies** — declare a vendored framework once in a catalog and
  select it from any project. Indexed once, shared by every project on the same
  build; search returns both, labelled `project` or `framework`.
- **Shared dependencies page**, chunk inspector on the map, running-job progress,
  storage diagnostics.
- **`ragtools.platform`** — one adapter per OS. Windows Task Scheduler, systemd
  user units, launchd agents, XDG autostart.
- **`ragtools.upgrade`** — scan, config migration, PATH repair, pre-flight gates,
  reconciliation gates, resumable state with an explicit rollback boundary.
- **Service-owned maintenance schedule** replacing OS keepalive tasks.
- MCP: `list_dependencies`, `add_dependency`, `set_project_dependencies`,
  `remove_dependency`, `find_definition`, `secret_audit`.

### Changed
- `dependency_paths` is now a legacy input, adopted into the catalog at load.
- Health reports the **store**, not just the process: a reachable service with an
  unreachable Qdrant is `degraded`, not green.
- Indexing streams in bounded windows — peak memory 2.46 GB → ~1.2 GB flat.
- `typer[all]` → `typer` (the extra no longer exists and warned on every install).

### Removed
- **The Windows watchdog scheduled task** (462 lines). Restart-on-failure is
  native to Task Scheduler, systemd and launchd; a polling task that flashed a
  console every fifteen minutes and had no non-Windows counterpart is replaced by
  the platform's own supervision.
- **`.vbs` shims from autostart.** Hiding a console is a process-creation flag,
  not a reason to ship an interpreted shim, so neither the service nor the tray
  registration goes through one any more. The Start Menu shortcut still uses
  `launch.vbs` — it starts the service if needed and opens the panel, which is a
  launcher's job rather than a workaround.

### Fixed
- **Windows autostart could not be registered by a standard user.** Registration
  went through `schtasks /sc onlogon`, which builds a logon trigger with no
  `<UserId>` — "at logon of *any* user" — and only an administrator may create
  that. A per-user product therefore needed elevation to start itself. It now
  registers from a task XML naming the account, which needs no elevation. Also
  settled, having been left at Windows' defaults: the service no longer refuses
  to start on battery, is no longer stopped when the machine switches to
  battery, and is no longer killed at the default 72-hour execution limit. The
  task now carries the native `RestartOnFailure` policy the retired watchdog was
  imitating by hand.
- Removing autostart also prunes the now-empty task folder — Task Scheduler
  keeps it after its last task is deleted, so uninstall left a `RAGTools` node
  behind in the scheduler tree.
- **Autostart started the service on the wrong data root on Windows.** The
  registration declares `RAG_PROFILE=installed`, which a systemd unit and a
  launchd plist can carry and a scheduled task cannot — so on Windows a source
  install fell back to the `dev` profile and the service that came up at login
  served a different index. The profile now travels as `rag service run
  --profile`, which every mechanism carries.
- `/api/projects/{id}/dependencies` reported only the legacy `dependency_paths`
  field, so a project declaring through the catalog read as `declared: []`
  while holding a linked, working corpus. It now also returns
  `declared_dependencies`.
- `StartLimitIntervalSec` was emitted in `[Service]`, where systemd ignores it —
  the crash-loop protection did nothing.
- A zombie process reported as alive, so a dead service read as running and stale
  PID files were never cleaned.
- Force-terminate sent `SIGTERM` on POSIX, so it could not kill a hung process.
- Index identity is verified before a state DB is trusted (caught a real
  27,895-chunk divergence).
- Framework corpora are deduplicated by resolved path when no build id exists —
  two projects each vendoring `<project>/odoo` previously shared one collection.
- Batched upserts and deletes; `TIME_WAIT` no longer exhausts the ephemeral range.

### Known limitations
- macOS has not been executed on real hardware; the launchd agent is schema-
  validated only. `.github/workflows/release-validation.yml` covers it once
  runners are enabled.
- Artifacts are unsigned. macOS builds require Developer ID and notarization
  before they are installable by anyone who did not build them.

---

## [2.7.0] — 2026-06-30 — Per-project "dev mode" + retrieval & security hardening

Source-code indexing is now a **per-project** toggle, not just the global `index_source_code`. Mark a project as a code/dev project (index its source code & config) or docs-only, independent of the global default — settable when adding a project, editable on existing ones, and via the CLI + an MCP tool. Secret-bearing files are always excluded regardless.

### Added
- **`ProjectConfig.index_source_code`** — a tri-state per-project override (`None` = inherit the global / `True` = index code & config / `False` = docs only). Existing projects inherit (zero migration).
- **Admin panel** — a "Dev mode" `<select>` on the add **and** edit project forms, plus a Code/Docs badge per row in the list.
- **CLI** — `rag project dev-mode <id> on|off|inherit` and `rag project add --mode inherit|code|docs`.
- **MCP tool** — `set_project_dev_mode(project, enabled, confirm_token)` (gated, default-on). Disabling purges code chunks, so it requires `confirm_token == project`; routes through the service HTTP API (single-process Qdrant).
- **API** — `index_source_code` on project create/update; a dedicated `POST /api/projects/{id}/dev-mode`; `/api/projects/configured` returns the raw + effective mode.

### Changed
- The scanner and the file watcher resolve `include_code` **per project**. The watcher deepest-match-attributes nested projects, so a code child under a docs parent is watched with its own mode (not the parent's).
- `_save_projects_to_toml` serializes via `model_dump(exclude_none=True)` so every `ProjectConfig` field persists (and a `None` override is omitted — `tomli_w` can't write `None`).

### Fixed
- Changing a project's effective dev mode triggers a **delete-aware** reindex (`reindex_project`), so disabling dev mode purges the project's now-excluded code chunks instead of leaving them stale.
- The project-list overlay spinner no longer gets stuck `active` and block the inline edit-form Save — an `outerHTML` swap (Edit button → edit form) detached the indicator's element so it was never cleared; the handler now clears all active section overlays after any htmx request.

### Tests
- +25 tests in `tests/test_dev_mode.py` across all layers (data model, persistence, pipeline, API/reindex, UI, CLI, MCP). Validated end-to-end against this repo's own code: index → search → toggle-off → purge.

### Added — retrieval & security hardening

- **Content-level secret redaction** (`secret_scan.py`). File-name exclusion is insufficient — secrets get pasted into READMEs/configs/source. The secret **value** is now masked at **index time** (never reaches the embedding or stored payload) and at **serve time** (masks values in points indexed before this shipped), while the **key name** is preserved so "which key does X use?" still answers. Provider patterns (Google/AWS/GitHub/Slack/Stripe/JWT/PEM) plus contextual `key = value` and labeled `Default:` / `API Key:` rules, with hex/base64 entropy floors to avoid false positives.
- **`secret_audit`** MCP tool + `GET /api/secret-audit` — reports `file:line` + rule name for secret material in the index, **never the value**, so you can locate and rotate.
- **`find_definition`** (`codegraph.py`) — cross-file code-graph v1: a symbol → likely definition sites (`file:line`). MCP tool + `GET /api/definitions`. Generic, LSP-complementary **discovery** (leads, not authority).
- **Source-class classification** (`source_class.py`) — orthogonal to Mode: tags each chunk **owned** / **vendored** / **generated**. `project_status` returns a `source_class_breakdown`; results carry the class so vendored/generated content can be visibly tagged and down-ranked.
- **Line anchors** (`chunking/anchors.py`) — every chunk now carries 1-based `line_start`/`line_end`; provenance renders `path:Lstart-end` for jump-to-source.
- **Chunk hygiene** (`chunking/hygiene.py`) — drops content-free chunks (separators, punctuation-only, near-empty) before embedding.
- **Code-first dev pipeline signals** — `dev_search` exposes a `code_indexed` flag and emits an explicit **"Docs mode — code not indexed"** notice, so an empty Project-Context result reads as "not indexed", not "feature absent".

### Changed — retrieval

- `SearchResult` and the search payload carry `line_start`/`line_end`, `source_class`, `chunk_type`, and symbol metadata; the formatter shows line spans, source-class tags, and reranks code-first by context priority (source code > APIs > workflows > architecture > docs).
- `project_status` adds `mode`, `mode_note`, `file_types`, `source_class_breakdown`, and a `stale` flag.

### Tests — hardening

- +11 test modules: `test_secret_scan`, `test_codegraph`, `test_source_class`, `test_chunk_hygiene`, `test_line_anchors`, `test_rerank_quality`, `test_search_metadata`, `test_failsafe_retrieval`, `test_generated_exclusion`, `test_dev_codefirst`, `test_coverage_status`. Full suite **868 passed, 1 skipped**.

---

## [2.6.0] — 2026-06-29 — Diagnostics & observability · lifecycle-owned watcher autostart (M3) · port-owner detection (L5)

### Added — Diagnostics & observability

- **Index-freshness detection (A-008).** `compute_index_freshness()` classifies
  `last_indexed` as never/fresh/stale/unknown against `stale_index_hours`
  (default 24); surfaced on `/api/status`, `/api/system-health`, and `rag doctor`.
- **Watcher health is no longer invisible.** `rag doctor` and `/api/system-health`
  now report watcher running/`last_error`; `/health` adds an additive
  `degraded` + `issues` signal (e.g. `watcher_not_running`) without changing the
  `status` liveness contract.
- **`rag doctor --json`** — stable machine-readable report (install_mode, service,
  index, freshness, watcher, projects, checks, recommended_actions) so tooling no
  longer parses the human table. New Watcher / Index-freshness / Project-path rows.

### Changed — Watcher autostart is lifecycle-owned (M3)

- **The file watcher now starts from the service lifecycle** (the FastAPI
  lifespan calls `autostart_watcher()`), replacing the delayed HTTP self-POST in
  `run.py` that could miss the readiness window and leave the watcher silently
  inactive. Startup is idempotent (no duplicate threads) and never fatal — a
  construct/start failure is recorded and surfaced, not raised.
- **An explicit user stop is respected.** A per-process desired-state flag means
  lifecycle autostart and the project-edit restart never re-start a watcher the
  user deliberately stopped. `/health` no longer flags a user-stopped watcher as
  `degraded`, and `/api/system-health` reports it as "stopped by user".
- **Richer watcher `state`** — adds `stopped` (user intent) and `autostart_failed`
  (a lifecycle autostart that could not construct/start the thread) on
  `/api/watcher/status`, `/api/system-health`, and `rag doctor`. All additive.

### Changed — service-status port-owner detection (L5)

- **`rag service status` no longer mistakes a foreign process for a healthy
  service.** A `200` on `/health` is only trusted as `ready` when the body
  carries the ragtools identity markers (`status=="ready"` + `collection` +
  `version`). A 200 that isn't ragtools-shaped, or any HTTP response on the port
  with no live ragtools PID, is reported as the additive status
  `port_occupied_foreign` (with a best-effort foreign PID); the CLI says so
  clearly and exits `1` (our service is not running). A ragtools `503` during
  startup with a live PID still reads as `starting`. The exit-code contract
  (`0` running/starting, `1` down, `2` internal error) is unchanged.

### Fixed

- **Watcher restart no longer self-deadlocks.** `_restart_watcher_if_running`
  (run after a project edit while the watcher is live) called the lock-acquiring
  route handlers while already holding the watcher lock — a re-entrant acquire on
  a non-reentrant `Lock` that hung the restart thread and every subsequent
  `/api/watcher/status` reader. It now calls the lock-free internals.
- **`/health` (and all routes) now return JSON on an uncaught 5xx** via a global
  exception handler, matching the documented contract (previously Starlette
  returned plain text).
- **Docs:** corrected the service-log path to `{data_dir}/data/logs/service.log`
  (was inconsistently `{data_dir}/logs/...`) in `CLAUDE.md` and `docs/decisions.md`.

---

## [2.5.5] — 2026-05-08

Packaging-only hotfix on top of v2.5.4 (no `rag.exe` code changes). Closes two install-flow gaps found in live testing.

### Fixed
- **Existing watchdog Scheduled Task is repaired on upgrade.** The installer now runs `rag.exe service watchdog install` *only when an existing `RAGTools Watchdog` task is detected* (new `HasRAGToolsWatchdogTask()` Inno check), re-registering it with the silent VBS launcher — no more console-window flash every 15 min. Users who never opted into the watchdog get no new task.
- **Tray icon appears immediately after install/upgrade.** The installer launches the freshly-written Startup VBS once post-install (hidden + `nowait`, gated on the `startup` task), so the icon no longer waits for the next Windows login.

---

## [2.5.4] — 2026-05-08

Hotfix on top of v2.5.3.

### Fixed
- **System-tray icon is now actually bundled.** v2.5.0–v2.5.3 shipped without `pystray` + `Pillow` in the PyInstaller bundle (`release.yml` installed `[dev,build]` only), so `rag tray` from a packaged install failed with `ModuleNotFoundError` and exited silently. Fix: `release.yml` installs `[dev,build,tray]` on all platforms and `rag.spec` lists `pystray` / `PIL` in `hiddenimports`.

---

## [2.5.3] — 2026-05-08

Bundle release: the Phase A API/contract pass plus Windows UX fixes.

### Added
- **`/health` 200 — `version` + `watcher_running`** (additive, Decision 16).
- **`/api/watcher/status` observability fields** — `last_started_at`, `last_error`, `last_error_at`, `consecutive_failures`. Older clients reading only `running` / `paths` / `project_count` are unaffected.
- **Decision 16 — API contracts are additive-only** — pins `scale.level` ⊆ `{ok, approaching, over}`, the `/health` 200 key set, and the `rag service status` exit codes.
- **Reference: HTTP API** documentation; first `docs/wiki-src/` wiki release; a rotating `tray.log` under `…\RAGTools\data\logs\`.

### Changed
- **`rag service status` exit codes — `0` / `1` / `2`** (was always-`0` in every state). Behavior change: any CI relying on the always-`0` contract will start failing — treat this as a correctness fix.

### Fixed
- **Watchdog Scheduled Task no longer flashes a console window every 15 min** — it runs `wscript.exe RAGTools-Watchdog.vbs` (a silent launcher) instead of the console-subsystem `rag.exe`.
- **Tray icon reliably appears after login** — the tray VBS sleeps 15 s to outwait `explorer.exe`'s systray initialisation.

---

## [2.5.2] — 2026-04-19

Small, focused patch on top of v2.5.1 covering two issues reported
immediately after the v2.5.1 install:

### Added — Service-started desktop notification

- **New `notify_service_started` helper** in `service/notify.py`. Fires a
  desktop toast ("RAG Tools is running — Click to open the admin panel")
  once the service is fully up and serving `/health` after login.
- **Dedup is boot-scoped.** Uses `psutil.boot_time()` plus a
  `boot_marker.json` file in the data dir so routine restarts inside the
  same boot session (crash respawn, supervisor bounce, user-initiated
  restart) do not re-fire the toast. A genuine reboot advances the boot
  timestamp and the toast fires again.
- **Respects the existing `desktop_notifications` toggle** and the shared
  `DesktopNotifier` cooldown machinery — no new user-visible settings.
- Wired into `service/run.py:_post_startup()` so it runs for both direct
  and supervised modes.

### Fixed — Tray icon missing after reboot

- **Installer now registers the tray's login-startup VBScript.** Before
  v2.5.2 the installer only called `rag.exe service install`; the
  equivalent `rag.exe tray install` step was missing, so
  `RAGTools-Tray.vbs` was never written to the Startup folder. After
  reboot the service came up but the tray did not. v2.5.2 adds the
  matching `[Run]` entry (gated on the same "Start on login" checkbox
  as the service registration) and the symmetric `[UninstallRun]`
  cleanup so uninstall removes the tray VBScript too.
- No code change to `tray_startup.py` — the CLI command
  (`rag tray install` / `rag tray uninstall`) and the underlying
  `install_tray_task()` function were already correct. The fix is
  purely that the installer now invokes them.

### Tests

- 5 new tests in `test_notify.py` for the service-started helper: first-
  boot fires, same-boot dedup, new-boot re-fires, `desktop_notifications=
  False` suppresses, psutil-unavailable suppresses.
- Full suite: 540 passed, 1 skipped (+5 new).

### Notes

- Manual validation path for the tray fix: install v2.5.2 over v2.5.1,
  reboot, verify both `RAGTools.vbs` and `RAGTools-Tray.vbs` exist under
  `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\`, and confirm
  the tray icon appears after login.

---

## [2.5.1] — 2026-04-18

Adds **first-class Linux (Ubuntu) packaging** to the release pipeline,
plus two targeted improvements discovered during v2.5.0 field use:
installer upgrade flow and an MCP `add_project` tool.

### Added — MCP `add_project` tool

- **`add_project(project_id, path, name?, enabled?)`** — new project-tier
  MCP tool so agents can onboard a folder the user asked about without
  leaving chat. Proxies `POST /api/projects` with full server-side
  validation: path must exist, be a directory, and not duplicate an
  existing project ID or path. Auto-indexes 3 s after the response.
- **Default ON** in the project-tools tier (alongside `run_index`,
  `reindex_project`, etc.). 2-second write-cooldown guard.
- **Proxy-only**: returns `SERVICE_DOWN` in degraded/direct mode —
  config writes require the running service.
- Admin panel "MCP Tool Access" card now lists `add_project` under
  Project tools so users can opt it out per-install.
- Deletion remains CLI-only (`rag project remove`) — destructive by
  design (wipes indexed Qdrant data).

### Fixed — Installer upgrade flow

- **Installer now force-closes running RAG processes before copying
  files.** Pre-v2.5.1, upgrading over a running install required ending
  `rag.exe` tasks manually in Task Manager because the tray / supervisor
  / MCP processes held file handles on `rag.exe`. Three-layer fix:
  - Inno Setup `CloseApplications=yes` + `RestartApplications=no` —
    Windows Restart Manager dialog offers to close running instances.
  - Belt-and-suspenders `taskkill /F /IM rag.exe /T` after the graceful
    `service stop`, covering any processes Restart Manager missed
    (tray, supervisor, orphaned workers). Runs on both install and
    uninstall paths.
  - `SetupMutex` prevents two installers running concurrently.
- **User data in `%LOCALAPPDATA%\RAGTools` is never touched** — only the
  install directory gets replaced.

### Added — Linux platform support

- **`RAGTools-{version}-linux-x86_64.tar.gz`** produced on every tag by a
  new `build-linux` job in `release.yml` (runs on `ubuntu-22.04`).
  PyInstaller one-dir bundle, same layout as the macOS tar.
- **Linux arm in `_get_app_dir`** — Ubuntu/Debian/Fedora/Arch resolve the
  app data directory to `$XDG_DATA_HOME/RAGTools`, falling back to
  `~/.local/share/RAGTools`. Honours the XDG Base Directory spec.
- **Cross-platform tests** — `test.yml` matrix now includes
  `ubuntu-22.04` alongside `windows-latest` and `macos-14`, with
  per-platform pip and HuggingFace cache paths.
- **Clipboard fallback chain** — tray's "Copy URL" action on Linux tries
  `wl-copy` (Wayland) → `xclip` → `xsel` via `shutil.which`, logging a
  warning instead of crashing when none are available. Previous behaviour
  shelled out to `xclip` unconditionally, which failed silently on
  minimal distros.
- **README Linux install section** with Ubuntu-primary instructions
  covering bundle extraction, clipboard package hint, and data-dir
  location.

### Notes

- **Platform status (Portability Audit Release Gate):**
  Windows: `READY`, macOS: `READY`, Linux: `READY` (previously
  `SOURCE_ONLY`).
- **Deferred on Linux**: system tray (Linux has no cross-distro tray
  equivalent with the pystray backends we use), login-startup helper
  (no systemd-user integration yet), Task Scheduler watchdog (Windows-
  only by design).
- **No behavioural changes** on Windows or macOS. `_get_app_dir`,
  `get_data_dir`, and `get_config_write_path` produce identical results
  on those platforms.

---

## [2.5.0] — 2026-04-18

A big reliability + agent-tooling release. Closes the "silent failure" class
from Mahmoud's April field report and opens the agent's MCP surface to
project-scoped operations with per-tool user-controlled access.

### Added — Reliability

- **Supervisor process** respawns the service on crash with exponential
  backoff (5 retries, 5 s → 32 s). After the budget is exhausted, writes
  `supervisor_gave_up.json` for post-mortem.
- **Fatal-crash recorder** in `run.py` captures any exception that would
  otherwise vanish silently, writing a full traceback + memory snapshot to
  `service.log` and a machine-readable `last_crash.json` marker.
- **Windows Task Scheduler watchdog** — auto-registered on packaged first
  launch. Runs `rag service watchdog check` every 15 minutes. If the
  supervisor AND service are both down, launches the service again. Covers
  OOM + reboot + supervisor-death cases the respawn loop can't.
- **Watcher crash detection** — file watcher now writes a `watcher_gave_up`
  marker after 5 failed restarts and fires a desktop notification.
- **Crash banner** in the admin panel renders dismissable alerts for
  service-crash / supervisor-gave-up / watcher-gave-up markers until
  reviewed. Dismiss renames the marker `*.reviewed.json` so it's preserved
  for post-mortem but no longer shown.
- **Launcher active wait** — `launch.vbs` now polls `/health` for up to
  30 s after starting the service, with a restart-once fallback for the
  "crashed shortly after startup" pattern.

### Added — Notifications

- **Desktop toast notifications** (Windows via `winotify`, macOS via
  `osascript`) for:
  - Service crash
  - Supervisor gave up
  - Watcher gave up
  - Project first-index complete
  - Knowledge-base rebuild complete
  - Qdrant collection crossing scale thresholds (approaching / over the
    20 k soft ceiling)
- **AUMID registration** so Windows shows the RAG Tools logo next to the
  notification title, WhatsApp / Slack style. Idempotent on first toast.
- **Notification toggle + test button** on the admin-panel Settings page.
  Respects the toggle: disabled → test button returns "disabled" instead
  of firing.
- **1-hour cooldown** on scale warnings so the watcher's periodic
  re-indexing doesn't spam the action center.

### Added — System-tray icon

- **`pip install ragtools[tray]`** extra bundles `pystray` + `Pillow`.
- `rag tray` — runs an independent tray process. Survives service crashes.
- `rag tray install/uninstall/status` — Windows Startup-folder registration
  so the tray auto-starts on login, silently (no console window).
- Brand logo + colored status badge (Slack/Discord style) for healthy /
  starting / down / unreachable / unknown.
- Right-click menu: Open admin panel, Copy admin URL, Restart service,
  Stop service, View logs, View backups, Quit tray.
- Grace window (45 s) for cold-start before switching to "unreachable".

### Added — Auto-backup

- New `src/ragtools/backup.py` module snapshots the SQLite state DB via
  SQLite's online-backup API (WAL-safe) before:
  - `rag rebuild` (full drop + re-index)
  - Project removal (admin panel or `rag project remove`)
  - Manual `rag backup create`
- `rag backup {list, create, prune, restore}` CLI with timestamped
  directories and `manifest.json` per snapshot.
- Automatic prune to keep the 10 most recent snapshots after each backup.
- `restore_backup` takes a pre-restore safety snapshot, so the restore is
  itself reversible.

### Added — MCP: per-tool access control

- Single `rag-mcp` server with per-tool access dict in `settings.mcp_tools`.
  Core tools always registered; optional tools are user-granted from the
  admin panel's new **"MCP Tool Access"** card.
- **Tiered defaults**: project tools (5 reads + 4 writes) enabled by default —
  the primary agent workflow tier. Debugging / diagnostics tools (9) disabled
  by default — operator-facing, granted individually when troubleshooting.
- Disabled tools are not registered at all: invisible to the agent, zero
  token cost, zero chance of accidental invocation.
- Fresh-install tool count: **3 core + 9 project = 12**. With all grants: **21**.
- **Admin UI groups tools by purpose**: "Project tools" (checked by default,
  shown first) + "Debugging / diagnostics" (unchecked, shown second), with
  per-group "Toggle group" quick-enable buttons.

### Added — MCP: Phase 1 diagnostics (9 optional tools)

- `service_status`, `recent_activity(limit?, level?)`, `tail_logs(source, limit?)`,
  `crash_history()`, `get_config()`, `get_ignore_rules()`, `get_paths()`,
  `system_health()`, `list_indexed_paths(project?, limit?)`.
- All return JSON envelopes `{ok, mode, as_of, data|error, hint?}`.
- First-line docstrings include WHEN / DO NOT USE guardrails to keep
  selection cost low.

### Added — MCP: Phase 2 project inspection (5 optional tools)

- `project_status(project)` — one-call orientation: enabled, path,
  file/chunk counts, last indexed, ignore-pattern count.
- `project_summary(project, top_files?)` — top files by chunk count.
- `list_project_files(project, limit?)` — state-DB file roster per project.
- `get_project_ignore_rules(project)` — the layered ignore rules for one
  project.
- `preview_ignore_effect(project, pattern)` — dry-run simulation: which
  files WOULD be excluded if this pattern were added. Does not modify
  configuration.

### Added — MCP: Phase 3 project writes (4 optional tools, user-granted)

- `run_index(project)` — incremental index, idempotent.
- `reindex_project(project, confirm_token)` — drop and rebuild one
  project's data. Requires `confirm_token == project_id` to defeat blind
  prompt-injected calls; auto-backed-up via the state-DB snapshot path.
- `add_project_ignore_rule(project, pattern)` / `remove_project_ignore_rule`
  — persist ignore-rule changes to `ragtools.toml` without an implicit
  reindex (agent must call `run_index` or `reindex_project` separately).
- All writes log to the activity feed with `source="mcp"` so the admin UI
  shows exactly what the agent did.

### Added — MCP: multi-project search

- `search_knowledge_base(projects=["a","b","c"])` — OR-semantics union
  search across a list of project IDs. One call instead of N.
- Backed by a new `projects` query-string parameter on `GET /api/search`
  and Qdrant `should`-filter support in `Searcher`.

### Added — CLI

- `rag project add-from-glob "D:/Work/*/docs"` — bulk-add projects from a
  glob pattern with a preview table and confirmation prompt. Supports
  `--exclude`, `--name-prefix`, `--dry-run`, `--yes`.
- `rag doctor` now includes **Login startup** and **Watchdog** rows so a
  silent auto-registration failure is impossible to miss.

### Changed

- `stop_service()` waits only 6 s for the process to exit after accepting
  HTTP shutdown, then force-kills. Cut worst-case stop time from ~35 s to
  ~16 s and unblocks external callers with tight `subprocess.run(timeout=10)`.
- Click 8 glob-expansion disabled globally via `windows_expand_args=False`
  so CLI args like `"D:/Work/*"` arrive intact at the Python side.
- Admin-panel Settings page adds **Notifications** card + **MCP Tool
  Access** card. Save handlers persist via `PUT /api/config`.
- `launch.vbs` completely rewritten with `IsHealthy`, `LogLine`,
  `WaitForHealthy` helpers + single-restart fallback.

### Fixed

- Stale `service.pid` after a hard crash is now self-healed: `_read_pid`
  removes files whose PID no longer exists, so `rag service status` and
  downstream callers see accurate "not running" state.
- Qdrant scale warnings surface in the admin UI, in `rag doctor`, and as
  desktop toasts when the 20 k soft ceiling is approached or crossed.
- `_save_projects_to_toml` writes absolute paths so packaged-mode
  post-restart reads don't resolve to the installed service's
  `%LOCALAPPDATA%\RAGTools` directory from the wrong CWD.

### Tests

- **498 passing / 1 skipped** (was 253 at v2.4.2 release). +245 tests
  covering supervisor, watchdog, tray, notify, crash history, backup,
  MCP per-tool registration, project scoping, confirm-token guard,
  multi-project search filter.

### Safety (MCP writes)

- All writes require proxy mode (service running); refuse cleanly with
  an actionable hint in degraded mode.
- `reindex_project` requires `confirm_token == project_id` — defeats
  blind injected calls that don't know the specific project the user
  is working on.
- Destructive operations (`add_project`, `remove_project`, `shutdown`,
  `backup restore`) are **permanently CLI-only** — never reachable from
  the agent.

---

## [2.4.2] — 2026-04-17

Patch release. macOS cross-platform support, MPS-memory crash fix,
full README rewrite.

## [2.4.1] — 2026-04-17

Critical hotfix: post-restart config path resolution in packaged mode
was reading from `C:\Windows\System32` (VBScript-inherited CWD).
Workaround: `get_config_write_path()` always uses
`%LOCALAPPDATA%\RAGTools\config.toml` in packaged mode.

## [2.4.0] — 2026-04-16

- Split-lock indexing (search stays responsive during re-index)
- Cross-file batch encoding
- 4-layer admin-UI loading states
- UI cleanup, codebase cleanup (6.4k lines removed)

## [2.3.0 and earlier]

See the `v2.0.0 → v2.3.1` history section of
[docs/RELEASE_LIFECYCLE.md](docs/RELEASE_LIFECYCLE.md) for the pre-changelog
history.
