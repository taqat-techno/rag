"""Full indexing pipeline: scan -> chunk -> embed -> upsert to Qdrant.

Supports both full and incremental indexing modes.
Ignore rules are applied by the scanner — the indexer does NOT re-check.
"""

from __future__ import annotations

import contextlib
import hashlib
from pathlib import Path
from typing import TYPE_CHECKING

from qdrant_client import QdrantClient
from qdrant_client.models import (
    Distance,
    Filter,
    FieldCondition,
    MatchAny,
    MatchValue,
    Modifier,
    OptimizersConfigDiff,
    PointStruct,
    SparseVectorParams,
    VectorParams,
)

from ragtools.chunking.dispatch import chunk_file
from ragtools.config import Settings
from ragtools.embedding.encoder import Encoder
from ragtools.indexing.scanner import (
    get_relative_path,
    scan_project,
)
from ragtools.indexing.state import IndexState
from ragtools.models import Chunk
from ragtools.retrieval.fusion import (
    DENSE_VECTOR,
    LEXICAL_VECTOR,
    document_sparse,
)
from ragtools.transport import retry_call

if TYPE_CHECKING:
    from ragtools.ignore import IgnoreRules


def assert_collection_model_compatible(client: QdrantClient, name: str, expected_dim: int) -> None:
    """Refuse an existing collection whose vector dimension != the current model's.

    A5 / §11.4: model metadata is enforced on every open. Qdrant records the
    vector dimension, so a collection built under a different model is caught
    here — before it returns silently-meaningless cosine scores — rather than
    discovered later. Best-effort: if the dimension can't be read (missing
    collection, unexpected shape), never raise a FALSE refusal.
    """
    try:
        vectors = client.get_collection(name).config.params.vectors
        actual_dim = getattr(vectors, "size", None)
    except Exception:
        return
    if actual_dim is not None and actual_dim != expected_dim:
        from ragtools.embedding.backend import ModelMismatchError

        raise ModelMismatchError(
            f"collection {name!r} was built with vector dimension {actual_dim}, "
            f"but the current model produces {expected_dim}. Re-index under the "
            "current model or open the correct collection — the stored vectors "
            "are not comparable."
        )


#: Segments a new collection starts with. See :func:`_create_collection`.
COLLECTION_SEGMENTS = 2


def _create_collection(client: QdrantClient, name: str, dim: int) -> None:
    """Create a collection in the 3.6.0 layout: hybrid-capable.

    The dense vector is the UNNAMED default vector, exactly as before 3.6.0, so
    every reader of it keeps working. The lexical channel is an additional
    named sparse vector whose IDF the engine computes (``Modifier.IDF``); the
    term-frequency half is ours (:func:`ragtools.retrieval.fusion.document_sparse`).

    Only NEW collections get it. Qdrant cannot add a sparse vector to an
    existing collection (measured on 1.15.5, server and embedded:
    ``update_collection`` answers "Not existing vector name"), so a collection
    built before 3.6.0 stays dense-only until the next rebuild creates a fresh
    one — nothing here ever imposes a re-index.

    ``default_segment_number`` is set because the engine's default (one segment
    per CPU core, 8 here) preallocates storage per segment per vector, and the
    sparse vector adds its own page to each. Measured on Qdrant 1.15.5 with 60
    points: dense-only 433 MB, hybrid 706 MB, hybrid with 2 segments 273 MB.
    Under ``per_project`` that fixed cost is paid once per project — 23 projects
    re-indexed at the default came to 21 GB, against 6.4 GB for the whole
    pre-3.6.0 index. The embedded engine ignores the setting.
    """
    client.create_collection(
        collection_name=name,
        vectors_config=VectorParams(size=dim, distance=Distance.COSINE),
        sparse_vectors_config={
            LEXICAL_VECTOR: SparseVectorParams(modifier=Modifier.IDF),
        },
        optimizers_config=OptimizersConfigDiff(default_segment_number=COLLECTION_SEGMENTS),
    )


def ensure_collection(client: QdrantClient, name: str, dim: int) -> None:
    """Create the collection if it doesn't exist; else verify it's compatible.

    Uses cosine distance and the specified vector dimension. If the collection
    already exists, its stored dimension must match ``dim`` (A5 refusal on a
    model mismatch) — it is not silently reused under the wrong model. An
    existing collection is never altered: one without the lexical vector stays
    dense-only (see :func:`_create_collection`).
    """
    existing = [c.name for c in client.get_collections().collections]
    if name in existing:
        assert_collection_model_compatible(client, name, dim)
        return

    _create_collection(client, name, dim)


def recreate_collection(client: QdrantClient, name: str, dim: int) -> None:
    """Drop and recreate the collection, guaranteeing a clean slate.

    Qdrant local mode may not fully release files on delete_collection,
    so we first try delete+create, falling back to deleting all points
    if the collection still exists with stale data.
    """
    try:
        client.delete_collection(name)
    except Exception:
        pass

    existing = [c.name for c in client.get_collections().collections]
    if name in existing:
        # Collection survived deletion (local mode quirk) — purge all points
        from qdrant_client.models import FilterSelector
        client.delete(
            collection_name=name,
            points_selector=FilterSelector(filter=Filter()),
        )
    else:
        _create_collection(client, name, dim)


def chunks_to_points(chunks: list[Chunk], embeddings, file_hash: str) -> list[PointStruct]:
    """Convert chunks + embeddings into Qdrant PointStruct objects.

    Args:
        chunks: List of Chunk objects from Stage 1 chunking.
        embeddings: numpy array of shape (len(chunks), dim).
        file_hash: SHA256 hash of the source file.

    Returns:
        List of PointStruct ready for upsert. Each carries BOTH vectors — the
        dense one under the default name and the lexical one under
        :data:`~ragtools.retrieval.fusion.LEXICAL_VECTOR` — built from the
        same enriched text the dense vector encodes. :func:`upsert_points`
        drops the lexical one for a collection that has no slot for it, so
        callers never need to know which kind of collection they write to.
    """
    points = []
    for chunk, embedding in zip(chunks, embeddings):
        point = PointStruct(
            id=chunk.chunk_id,
            vector={
                DENSE_VECTOR: embedding.tolist(),
                LEXICAL_VECTOR: document_sparse(chunk.text),
            },
            payload={
                "project_id": chunk.project_id,
                "file_path": chunk.file_path,
                "chunk_index": chunk.chunk_index,
                "text": chunk.raw_text,
                "headings": chunk.headings,
                "token_count": chunk.token_count,
                "line_start": chunk.line_start,
                "line_end": chunk.line_end,
                "file_hash": file_hash,
                # Code/document metadata (defaults keep older points compatible)
                "file_name": chunk.file_name,
                "extension": chunk.extension,
                "language": chunk.language,
                "chunk_type": chunk.chunk_type,
                "source_class": chunk.source_class,
                "module": chunk.module,
                "class_name": chunk.class_name,
                "function_name": chunk.function_name,
                "symbols": chunk.symbols,
                "imports": chunk.imports,
                "exports": chunk.exports,
                "signature": chunk.signature,
            },
        )
        points.append(point)
    return points


#: Estimated request-body bytes per upsert request. A point ceiling alone does
#: not bound the REQUEST: 100 points of ordinary prose is about a megabyte, but
#: 100 points holding whole vendored source classes is many times that. Size
#: matters more now that a failed batch is RESENT — a retry of a 40 MB body
#: pays the whole cost again, and a body that large is exactly the one whose
#: write is slow enough to meet a timeout in the first place.
#:
#: Estimated rather than measured: serialising every batch a second time just
#: to learn its length would cost more than the bound saves, and both variable
#: parts of a point are known without serialising it.
_UPSERT_BATCH_BYTES = 2 * 1024 * 1024

#: A 384-dim vector renders as JSON text, not as floats — roughly 20 characters
#: per dimension once a sign, a decimal point and an exponent are counted.
_VECTOR_JSON_BYTES_PER_DIM = 20

#: Flat allowance for the payload's fixed fields (paths, headings, symbol
#: lists, hashes). Deliberately generous: over-estimating splits a batch one
#: point early, under-estimating is how the ceiling stops being one.
_POINT_OVERHEAD_BYTES = 512


def _point_bytes(point) -> int:
    """Estimated wire size of one point. See :data:`_UPSERT_BATCH_BYTES`."""
    vector = getattr(point, "vector", None)
    dims = 0
    if isinstance(vector, dict):
        dense = vector.get(DENSE_VECTOR)
        dims = len(dense) if isinstance(dense, (list, tuple)) else 0
        sparse = vector.get(LEXICAL_VECTOR)
        # An index and a value per term: about one dimension's worth of JSON.
        dims += len(getattr(sparse, "indices", None) or ())
    elif isinstance(vector, (list, tuple)):
        dims = len(vector)
    payload = getattr(point, "payload", None) or {}
    text = payload.get("text") or ""
    return dims * _VECTOR_JSON_BYTES_PER_DIM + len(text) + _POINT_OVERHEAD_BYTES


def _upsert_batches(points, batch_size: int, max_bytes: int):
    """Split ``points`` by whichever ceiling — count or bytes — is reached first.

    A single point larger than ``max_bytes`` is still emitted, alone: refusing
    it would drop content, and looping to make it fit would never terminate.
    """
    batch: list = []
    size = 0
    for point in points:
        cost = _point_bytes(point)
        if batch and (len(batch) >= batch_size or size + cost > max_bytes):
            yield batch
            batch, size = [], 0
        batch.append(point)
        size += cost
    if batch:
        yield batch


def upsert_points(
    client: QdrantClient,
    collection_name: str,
    points: list[PointStruct],
    batch_size: int = 100,
    *,
    max_bytes: int = _UPSERT_BATCH_BYTES,
    sleep=None,
) -> int:
    """Upsert points into Qdrant in batches, retrying transient failures.

    A 17-minute rebuild died here on a single ``WinError 10048`` — ephemeral
    port exhaustion, the same failure class ``_DELETE_BATCH`` below was written
    for. Batching the deletes stopped this path PROVOKING it; it never made the
    path survive one, and the ports are shared with every other process on the
    machine, so it cannot. :func:`ragtools.transport.retry_call` is what makes
    the error cost a retry instead of the run.

    Re-sending a batch is safe by construction and needs no bookkeeping: a point
    id is ``sha256(project::path::index)`` (``chunking.common.make_chunk_id``),
    so a resent batch overwrites exactly the ids it wrote before. There is no
    window in which a retry duplicates a vector.

    Args:
        sleep: injected by tests so the retry schedule costs no wall-clock.
            Nothing in production passes it.

    Returns: total number of points upserted.
    """
    extra = {} if sleep is None else {"sleep": sleep}
    # Only points built by ``chunks_to_points`` carry a lexical vector; a
    # caller passing dense-only points needs no layout check (and no round trip).
    carries_lexical = any(isinstance(p.vector, dict) for p in points)
    if carries_lexical and not _accepts_lexical(client, collection_name, extra):
        points = [_dense_only(p) for p in points]
    total = 0
    for batch in _upsert_batches(points, batch_size, max_bytes):
        retry_call(
            lambda b=batch: client.upsert(collection_name=collection_name, points=b),
            describe=f"upsert {len(batch)} points into {collection_name!r}",
            **extra,
        )
        total += len(batch)
    return total


def _accepts_lexical(client: QdrantClient, collection_name: str, extra: dict) -> bool:
    """Does the target collection have a slot for the lexical vector?

    Asked of the engine once per call, with the same retry as the upsert: a
    transient failure here must not decide the answer. Guessing "no" would
    write points without their lexical vector into a hybrid collection —
    silently, and they would never match a lexical query.
    """
    params = retry_call(
        lambda: client.get_collection(collection_name).config.params,
        describe=f"read the vector layout of {collection_name!r}",
        **extra,
    )
    return LEXICAL_VECTOR in (getattr(params, "sparse_vectors", None) or {})


def _dense_only(point: PointStruct) -> PointStruct:
    """The point as a pre-3.6.0 collection stores it: the dense vector alone."""
    vector = point.vector
    if isinstance(vector, dict):
        return PointStruct(id=point.id, vector=vector[DENSE_VECTOR], payload=point.payload)
    return point


def delete_file_points(
    client: QdrantClient,
    collection_name: str,
    file_path: str,
) -> None:
    """Delete all points belonging to a specific file from Qdrant."""
    retry_call(
        lambda: client.delete(
            collection_name=collection_name,
            points_selector=Filter(
                must=[FieldCondition(key="file_path", match=MatchValue(value=file_path))]
            ),
        ),
        describe=f"delete one file's points from {collection_name!r}",
    )


#: Paths per delete request. Each `client.delete` is one HTTP round-trip to a
#: managed/external server, and Windows' default dynamic port range is only
#: 16,384 with sockets held in TIME_WAIT afterwards — so deleting one file per
#: request exhausts the range on a large project. Chunked (rather than one
#: unbounded request) to keep the filter body a sane size.
_DELETE_BATCH = 256


def delete_files_points(
    client: QdrantClient,
    collection_name: str,
    file_paths,
) -> int:
    """Delete every point belonging to ANY of ``file_paths``. Returns the count.

    The batched form of :func:`delete_file_points`. Re-indexing 38,286 files
    made 38,286 delete calls and died with ``WinError 10048`` (and, once the
    range was under pressure, ``WinError 10053``); this turns the same work into
    roughly ``len(paths) / 256`` requests.
    """
    paths = [p for p in dict.fromkeys(file_paths) if p]   # de-dupe, keep order
    if not paths:
        return 0
    for i in range(0, len(paths), _DELETE_BATCH):
        window = paths[i : i + _DELETE_BATCH]
        # Retried like the upsert beside it. A delete by filter is idempotent:
        # the second attempt removes whatever the first one left.
        retry_call(
            lambda w=window: client.delete(
                collection_name=collection_name,
                points_selector=Filter(
                    must=[FieldCondition(key="file_path", match=MatchAny(any=w))]
                ),
            ),
            describe=f"delete {len(window)} files' points from {collection_name!r}",
        )
    return len(paths)


def hash_file(file_path: Path) -> str:
    """Compute SHA256 hash of a file."""
    return hashlib.sha256(file_path.read_bytes()).hexdigest()


def apply_source_class_and_redaction(chunks, relative_path: str):
    """Assign ``source_class`` and redact secret VALUES in-place — the ONE
    authoritative indexing hygiene step (S1/A1).

    ``index_file`` (CLI / watcher / rebuild) and ``QdrantOwner`` (service) both
    call this, so a secret value can never be embedded or stored, and every
    point carries a real source class rather than the model default ``owned``.
    """
    from ragtools.source_class import classify_source_class
    from ragtools.secret_scan import redact_text

    sc = classify_source_class(relative_path)
    for chunk in chunks:
        chunk.source_class = sc
        chunk.text = redact_text(chunk.text)
        chunk.raw_text = redact_text(chunk.raw_text)
    return chunks


def index_file(
    client: QdrantClient,
    encoder: Encoder,
    collection_name: str,
    project_id: str,
    file_path: Path,
    relative_path: str,
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
    secret_allowlist: tuple[str, ...] = (),
    window_stats: dict | None = None,
    write_lock=None,
) -> int:
    """Index a single file: chunk -> embed -> upsert.

    ``chunk_size`` / ``chunk_overlap`` are real tokens of the embedding model;
    ``None`` means the model window and the default overlap (``chunking/budget``).
    ``window_stats``, when given, accumulates ``chunks_over_window`` and
    ``truncated_tokens`` for the chunks actually embedded — what the encoder
    would silently drop. Both must stay 0; the run reports them rather than
    assuming it.

    Secret-bearing files are skipped here too (defense in depth — the scanner
    already excludes them at discovery), so their contents never reach Qdrant.

    Returns: number of chunks indexed (0 if the file is secret or unsupported).
    """
    from ragtools.ignore import is_secret

    if is_secret(relative_path, secret_allowlist):
        return 0

    file_hash = hash_file(file_path)

    chunks = chunk_file(
        file_path=file_path,
        project_id=project_id,
        relative_path=relative_path,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
    )

    if not chunks:
        return 0

    # Source-class + secret redaction — the ONE authoritative hygiene step,
    # shared with the service (owner) index path so neither can be bypassed.
    apply_source_class_and_redaction(chunks, relative_path)

    if window_stats is not None:
        from ragtools.chunking.budget import window_report

        # recount=True: redaction above may have changed the text since the
        # chunker counted it, and this must describe what is embedded.
        report = window_report(chunks, recount=True)
        window_stats["chunks_over_window"] = (
            window_stats.get("chunks_over_window", 0) + report.over_window)
        window_stats["truncated_tokens"] = (
            window_stats.get("truncated_tokens", 0) + report.truncated_tokens)

    # Encode the enriched text (with heading prefix) for embedding
    texts = [chunk.text for chunk in chunks]
    embeddings = encoder.encode_batch(texts)

    points = chunks_to_points(chunks, embeddings, file_hash)
    # Only the write is serialised with the caller's other users of `client`.
    # Chunking and encoding above need nothing shared but the encoder, which
    # locks itself per slice; holding `write_lock` across them is what stopped
    # search for ten minutes while one 37,209-chunk file was encoded.
    with write_lock if write_lock is not None else contextlib.nullcontext():
        upsert_points(client, collection_name, points)

    return len(chunks)


def run_full_index(
    settings: Settings | None = None,
    project_id: str | None = None,
    ignore_rules: IgnoreRules | None = None,
    *,
    client=None,
    encoder=None,
) -> dict:
    """Run a full indexing pipeline (no state tracking, re-indexes everything).

    Args:
        settings: Configuration. Uses defaults if None.
        project_id: If provided, only index this project.
        client/encoder: Injected for testing / dispatch reuse; created if None.

    Returns:
        dict with indexing statistics.
    """
    if settings is None:
        settings = Settings()

    from ragtools.collection_router import build_router

    if client is None:
        client = settings.get_qdrant_client()
    if encoder is None:
        encoder = Encoder(settings.embedding_model, backend=settings.encoder_backend)

    router, _registry, _frameworks = build_router(settings)
    try:
        for name in router.all_collections():
            ensure_collection(client, name, encoder.dimension)

        if ignore_rules is None:
            from ragtools.ignore import IgnoreRules
            ignore_rules = IgnoreRules(
                content_root=settings.content_root,
                global_patterns=settings.ignore_patterns,
                use_ragignore=settings.use_ragignore_files,
                secret_allowlist=settings.secret_allowlist,
            )

        files = scan_project(settings.content_root, project_id=project_id,
                             ignore_rules=ignore_rules,
                             include_code=getattr(settings, "index_source_code", False))

        stats = {
            "files_indexed": 0,
            "chunks_indexed": 0,
            "chunks_over_window": 0,
            "truncated_tokens": 0,
            "projects": set(),
        }

        for pid, file_path in files:
            relative_path = get_relative_path(file_path, settings.content_root)
            collection = router.write_collection(pid)
            ensure_collection(client, collection, encoder.dimension)
            count = index_file(
                client=client,
                encoder=encoder,
                collection_name=collection,
                project_id=pid,
                file_path=file_path,
                relative_path=relative_path,
                chunk_size=settings.chunk_size,
                chunk_overlap=settings.chunk_overlap,
                secret_allowlist=tuple(settings.secret_allowlist),
                window_stats=stats,
            )
            stats["files_indexed"] += 1
            stats["chunks_indexed"] += count
            stats["projects"].add(pid)

        stats["projects"] = sorted(stats["projects"])
        return stats
    finally:
        # The router owns SQLite handles; a leaked one keeps the .db locked.
        router.close()


# NOTE: ``index_by_strategy`` and ``run_per_project_index`` lived here as the
# opt-in cutover seam. They are gone: both `run_full_index` and
# `run_incremental_index` now resolve collections through
# :class:`~ragtools.collection_router.CollectionRouter`, so per-project indexing
# is not a separate pipeline to dispatch to — it is the same pipeline with a
# different router answer.
#
# Keeping them would have meant two per-project indexers, and the second one was
# strictly weaker: no state tracking (so no incremental and no delete
# detection), no progress/cancellation, and no redaction or source-class
# tagging. Anything that reached it silently lost those guarantees.


def run_incremental_index(
    settings: Settings | None = None,
    project_id: str | None = None,
    ignore_rules: IgnoreRules | None = None,
) -> dict:
    """Run incremental indexing: only process new, changed, or deleted files.

    Args:
        settings: Configuration. Uses defaults if None.
        project_id: If provided, only index this project.

    Returns:
        dict with indexing statistics:
        {
            "indexed": int,    # New or changed files processed
            "skipped": int,    # Unchanged files skipped
            "deleted": int,    # Removed files cleaned up
            "chunks_indexed": int,
            "projects": list[str],
        }
    """
    if settings is None:
        settings = Settings()

    from ragtools.collection_router import build_router

    client = settings.get_qdrant_client()
    encoder = Encoder(settings.embedding_model, backend=settings.encoder_backend)
    state = IndexState(settings.state_db)

    # The CLI writes vectors too, so it resolves collections exactly the way the
    # service does. Without this, `rag index` under a per-project config wrote
    # everything into the shared collection and the results were invisible.
    router, _registry, _frameworks = build_router(settings)
    for name in router.all_collections():
        ensure_collection(client, name, encoder.dimension)

    if ignore_rules is None:
        from ragtools.ignore import IgnoreRules
        ignore_rules = IgnoreRules(
            content_root=settings.content_root,
            global_patterns=settings.ignore_patterns,
            use_ragignore=settings.use_ragignore_files,
            secret_allowlist=settings.secret_allowlist,
        )

    # Discover current files on disk
    files = scan_project(settings.content_root, project_id=project_id, ignore_rules=ignore_rules,
                         include_code=getattr(settings, "index_source_code", False))
    current_paths = {get_relative_path(fp, settings.content_root) for _, fp in files}

    # Detect deleted files (in state but not on disk)
    tracked_paths = state.get_all_paths()
    if project_id:
        # Only consider deletions within the specified project
        project_records = state.get_all_for_project(project_id)
        tracked_paths = {r["file_path"] for r in project_records}

    deleted_paths = tracked_paths - current_paths

    stats = {
        "indexed": 0,
        "skipped": 0,
        "deleted": 0,
        "chunks_indexed": 0,
        "chunks_over_window": 0,
        "truncated_tokens": 0,
        "projects": set(),
    }

    # Handle deleted files. The state row names the owning project — and so the
    # collection — so read it before `state.remove` drops the row.
    # Group by destination first, so this is a handful of requests rather than
    # one per removed file (see delete_files_points on why that matters).
    _drop: dict[str, list[str]] = {}
    for del_path in deleted_paths:
        record = state.get(del_path) or {}
        del_pid = record.get("project_id")
        try:
            targets = [router.write_collection(del_pid)] if del_pid else router.all_collections()
        except Exception:  # noqa: BLE001 — project deregistered: sweep everything
            targets = router.all_collections()
        for coll in targets:
            _drop.setdefault(coll, []).append(del_path)
    for coll, paths in _drop.items():
        delete_files_points(client, coll, paths)
    for del_path in deleted_paths:
        state.remove(del_path)
        stats["deleted"] += 1

    # Process current files
    for pid, file_path in files:
        relative_path = get_relative_path(file_path, settings.content_root)
        current_hash = IndexState.hash_file(file_path)

        if not state.file_changed(relative_path, current_hash):
            stats["skipped"] += 1
            continue

        collection = router.write_collection(pid)
        ensure_collection(client, collection, encoder.dimension)
        # File is new or changed — delete old chunks (if any), then re-index
        delete_file_points(client, collection, relative_path)

        count = index_file(
            client=client,
            encoder=encoder,
            collection_name=collection,
            project_id=pid,
            file_path=file_path,
            relative_path=relative_path,
            chunk_size=settings.chunk_size,
            chunk_overlap=settings.chunk_overlap,
            secret_allowlist=tuple(settings.secret_allowlist),
            window_stats=stats,
        )

        state.update(
            file_path=relative_path,
            project_id=pid,
            file_hash=current_hash,
            chunk_count=count,
        )

        stats["indexed"] += 1
        stats["chunks_indexed"] += count
        stats["projects"].add(pid)

    stats["projects"] = sorted(stats["projects"])
    state.close()
    # The router owns SQLite handles; a leaked one keeps the .db file locked.
    router.close()
    return stats
