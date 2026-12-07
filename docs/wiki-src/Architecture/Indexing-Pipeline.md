# Architecture: Indexing Pipeline

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Related decisions** | Repository `CLAUDE.md` — "Architecture Decisions (Non-Negotiable)": Chunking, Embeddings, deterministic chunk IDs. `docs/decisions.md` — Decision 12 (encoder thread safety). |

## Context

The indexing pipeline converts files on disk into Qdrant points with stable IDs, minimizing redundant work. Determinism matters: the same file indexed twice must produce the same chunk IDs so upserts are idempotent.

## Decision link

- Repository `CLAUDE.md` — chunking strategy, embedding model, deterministic chunk IDs (these are not numbered entries in `docs/decisions.md`).

## Diagram

```mermaid
flowchart TD
    Trigger([Trigger: CLI via service, admin panel,<br/>watcher, startup sync, project change]) --> Scan
    Scan["Scanner:<br/>scan_configured_projects<br/>per-project mode + ignore rules + secrets"] --> Files[(list of project_id, file)]
    Files --> Purge["Purge vectors + state rows<br/>for files no longer on disk"]
    Purge --> Loop{For each file}
    Loop --> Hash[SHA-256 file bytes]
    Hash --> Cmp{"Incremental, hash unchanged<br/>and index identity trusted?"}
    Cmp -- yes --> Skip[Skip file]
    Cmp -- no --> Chunk["chunk_file dispatcher:<br/>markdown / code / config chunker<br/>400 tokens, 100 overlap"]
    Chunk --> Hyg["source_class + secret redaction"]
    Hyg --> Window["Window of 30 files<br/>(take owner RLock)"]
    Window --> Encode["Encoder:<br/>encode_batch, batch_size 64<br/>normalize_embeddings=True"]
    Encode --> Upsert["Delete the files' old points,<br/>upsert into router.write_collection(project)"]
    Upsert --> State["Update state DB:<br/>path + project + hash + chunk count"]
    State --> Loop
    Skip --> Loop
    Loop --> Done["Invalidate map cache<br/>stamp index identity<br/>update activity log"]
```

## Walkthrough

1. **Scan.** The service (`QdrantOwner._scan_files`) calls `scanner.scan_configured_projects` over the configured `[[projects]]`. Each project is walked with `os.walk`, pruning ignored directories before descent. A file is kept only if `chunking.languages.classify_file` supports it, the project's mode (`docs` / `code` / `general`) admits it, it is not secret-bearing, it is not matched by the three-layer ignore rules (built-in, config `[ignore].patterns` + per-project patterns, `.ragignore` files), and it is not inside a declared shared dependency. Nested projects: a file belongs to the deepest project that contains it.

2. **Deletion detection.** Files recorded in `index_state.db` but no longer found by the scan have their points and state rows removed — in both full and incremental runs.

3. **Per-file hash check.** In an incremental run, a file whose SHA-256 matches the recorded hash is skipped — unless the state DB no longer describes the current store (storage engine or collection layout changed) or that project's own mapping moved, in which case it is re-indexed. A full index re-indexes every file.

4. **Chunk.** `chunking/dispatch.py:chunk_file` routes by classification: documentation to `chunking/markdown.py` (split at `##`, `###`, `####`; sections over `chunk_size` fall back to paragraph, then sentence splits; 100-token overlap), source code to `chunking/code.py`, config/data to `chunking/config_files.py`.

5. **Hygiene.** `apply_source_class_and_redaction` assigns `source_class` and redacts secret values in both the embedded text and the stored text.

6. **Context header.** The embedded `text` carries a prefix; the stored payload `text` is the raw chunk. For Markdown the prefix is the heading hierarchy (e.g. `Architecture > Service\n\n<body>`); code and config chunks use `language file_name > symbol/heading path`.

7. **Encode.** Files are processed in windows of 30 (`_INDEX_BATCH_SIZE`). Chunking happens outside the lock; the encode, Qdrant writes and state update for a window run under `QdrantOwner`'s `threading.RLock`. `Encoder.encode_batch` defaults to `batch_size=64` with `normalize_embeddings=True`.

8. **Deterministic ID.** Chunk UUID = first 32 hex chars of `sha256(project_id::file_path::chunk_index)` formatted as a UUID. This keeps upserts idempotent.

9. **Upsert.** For each window, the files' existing points are deleted first (so a file that shrank does not keep its higher-index chunks), then `PointStruct`s are upserted into `CollectionRouter.write_collection(project_id)` — `markdown_kb` under the `shared` layout, `proj_<uuid>` under `per_project`.

10. **State update.** SQLite records path, project, hash and chunk count only after the vectors land. Then the map cache is invalidated, the index identity is stamped, and the activity log is updated.

Only one indexing run executes at a time (`QdrantOwner._index_mutex`, non-blocking). A second caller — e.g. a watcher tick during a rebuild — gets `{"busy": true}` instead of waiting; the watcher then queues its changes for replay.

## Payload

Each point's payload carries `project_id`, `file_path` (`<project_id>/<path inside the project>`), `chunk_index`, `text` (raw, redacted), `headings`, `token_count`, `line_start`, `line_end`, `file_hash`, `file_name`, `extension`, `language`, `chunk_type`, `source_class`, `module`, `class_name`, `function_name`, `symbols`, `imports`, `exports`, `signature`.

## Code paths

- `src/ragtools/indexing/scanner.py` — `scan_configured_projects`, `discover_indexable_files`, ignore pruning.
- `src/ragtools/indexing/state.py` — SQLite state DB.
- `src/ragtools/chunking/dispatch.py` — `chunk_file` routing; `chunking/markdown.py`, `chunking/code.py`, `chunking/config_files.py`.
- `src/ragtools/embedding/encoder.py` — batch encoding.
- `src/ragtools/indexing/indexer.py` — `chunks_to_points`, `upsert_points`, `apply_source_class_and_redaction`, collection create/verify.
- `src/ragtools/service/owner.py` — `run_full_index`, `run_incremental_index`, windowed `_flush_window`, shared encoder and client.
- `src/ragtools/collection_router.py` — which collection a project writes to.

## Edge cases

- **File with only one heading smaller than chunk_size** — single chunk, still with heading prepended.
- **Empty or unchunkable file** — produces no chunks; any vectors it had before are dropped.
- **Huge file with no headings** — paragraph/sentence fallback handles it; risk is very low-quality chunks. Add headings upstream.
- **File renamed without content change** — seen as a delete of the old path plus a new file; the old path's points are removed by deletion detection on the next run.
- **File vanishes between scan and read** — skipped and counted, not an error.
- **File modified during indexing** — SHA-256 is of the bytes read; if the file changes after the hash, the state DB records a stale hash. The watcher picks it up again on the next change event.

## Invariants

- Identical inputs produce identical chunk UUIDs (deterministic).
- The context header is in the embedding input but not in the stored payload text.
- While the service runs, `QdrantOwner` is the sole writer to the collections.
- Incremental mode never re-embeds a file whose hash is unchanged, unless the index identity says the store changed.
- State rows are written only after their vectors are written.
