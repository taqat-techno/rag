"""Search the knowledge base: dense, or dense fused with the lexical channel.

How a result is RANKED and what its ``score`` MEANS are separate questions
since 3.6.0, and answered separately:

* **Rank.** Under ``retrieval_mode = "hybrid"``, a collection that carries the
  lexical vector is searched by both channels and the two rankings are fused
  by RRF — inside the engine for one collection, by
  :func:`~ragtools.retrieval.fusion.reciprocal_rank_fusion` across several. A
  collection without it (built before 3.6.0) is searched dense-only, and a
  search may mix both kinds. Results come back in RANK order.
* **Score.** ``score`` stays the dense cosine similarity of the hit to the
  query, for every result, whichever channel found it. An RRF value is a
  function of rank alone (the top hit of one channel always scores 0.5), so
  reporting it would make the 0.3 threshold and the HIGH/MODERATE/LOW labels
  meaningless — and external readers already treat ``score`` as a similarity.
* **Threshold.** Applied to that cosine, on the final list, exactly as before:
  no result below ``score_threshold`` is returned. A lexical match that is
  semantically weaker than the threshold is therefore dropped; the lexical
  channel can PROMOTE a hit above the threshold, never admit one below it.
* **Confidence.** Derived from the cosine, unchanged.

Consequence worth knowing: under hybrid ranking, results are not necessarily
in descending ``score`` order.
"""

import logging

import numpy as np
from qdrant_client import QdrantClient
from qdrant_client.models import (
    FieldCondition,
    Filter,
    Fusion,
    FusionQuery,
    MatchValue,
    Prefetch,
)

from ragtools.collection_router import identity_from_name
from ragtools.config import Settings
from ragtools.embedding.encoder import Encoder
from ragtools.models import SearchResult
from ragtools.retrieval.fusion import (
    DENSE_VECTOR,
    ENGINE_RRF_K,
    LEXICAL_VECTOR,
    collection_is_hybrid,
    query_sparse,
    reciprocal_rank_fusion,
)
from ragtools.retrieval.scope import resolve_scope

logger = logging.getLogger("ragtools.retrieval.searcher")


def _score_to_confidence(score: float) -> str:
    """Map a similarity score to a confidence label."""
    if score >= 0.7:
        return "HIGH"
    elif score >= 0.5:
        return "MODERATE"
    return "LOW"


def point_to_search_result(point, scope: str = "project",
                           scope_source: str = "",
                           score: float | None = None) -> SearchResult:
    """Map a Qdrant point to a :class:`SearchResult` (serve-time redaction applied).

    Shared by the single-collection :class:`Searcher` and the multi-collection
    per-project search path, so both return the same result type regardless of
    which collection model produced the hit.

    ``score`` overrides ``point.score`` — the hybrid path passes the hit's
    dense cosine, because the engine's score for a fused hit is an RRF value
    (see the module docstring).

    ``scope`` records WHICH KIND of collection answered — a project's own, or a
    framework corpus it links. The reader needs that: "your code does X" and
    "the framework you vendor does X" lead to different next actions, and the
    payload alone cannot say which, because a framework chunk carries the
    framework's id rather than the project's.

    ``scope_source`` names that source in terms the reader can act on — the
    project id, or the dependency's corpus id — never the ``proj_<uuid>``
    collection it happens to be stored in. Both come from
    :meth:`Searcher.collection_identities`.
    """
    from ragtools.secret_scan import redact_text

    payload = point.payload or {}
    served_text = redact_text(payload.get("text", "") or "")
    if score is None:
        score = point.score
    return SearchResult(
        chunk_id=str(point.id),
        score=score,
        text=served_text,
        raw_text=served_text,
        file_path=payload.get("file_path", ""),
        project_id=payload.get("project_id", ""),
        headings=payload.get("headings", []),
        confidence=_score_to_confidence(score),
        line_start=payload.get("line_start", 0) or 0,
        line_end=payload.get("line_end", 0) or 0,
        language=payload.get("language", "") or "",
        chunk_type=payload.get("chunk_type", "documentation") or "documentation",
        source_class=payload.get("source_class", "owned") or "owned",
        class_name=payload.get("class_name"),
        function_name=payload.get("function_name"),
        symbols=payload.get("symbols", []) or [],
        imports=payload.get("imports", []) or [],
        exports=payload.get("exports", []) or [],
        signature=payload.get("signature", "") or "",
        scope=scope,
        scope_source=scope_source,
    )


class Searcher:
    """Searches the Qdrant knowledge base for relevant chunks."""

    def __init__(
        self,
        client: QdrantClient,
        encoder: Encoder,
        settings: Settings | None = None,
        collections: list[str] | None = None,
        router=None,
    ):
        self.client = client
        self.encoder = encoder
        self.settings = settings or Settings()
        #: The routing authority, when the caller has one. It is what turns a
        #: collection NAME into what that collection IS — see
        #: :meth:`collection_identities`. Optional so a bare Searcher still
        #: works; without it the naming scheme is read instead, which knows the
        #: kind but not which project owns a ``proj_<uuid>``.
        self.router = router
        #: Routed collections this searcher reads when a call does not name its
        #: own. Every caller that built a bare Searcher — dev-search, MCP direct
        #: mode, the CLI's offline branch, the code graph — silently fell back
        #: to the legacy single-collection name, which under per_project does
        #: not exist. The query then raised, the exception was swallowed as
        #: "no matches", and `/api/dev-search` answered `count: 0` for a project
        #: holding 1,716 chunks.
        self.default_collections = list(collections or [])

    def resolve_collections(self, explicit: list[str] | None = None) -> list[str]:
        """Which collections a read touches. ONE place decides.

        The fallback is STRATEGY-AWARE, and that is the whole distinction the
        v3.4 code missed. Under ``shared`` the configured name IS the
        collection, so reading it is correct compatibility. Under
        ``per_project`` it names nothing that exists — the query raised, the
        caller swallowed it as "no matches", and ``/api/dev-search`` answered
        ``count: 0`` for a project holding 1,716 chunks.

        Refusing beats guessing: a wrong answer here is indistinguishable from
        a real one. Every reader (search, the code graph) comes through here so
        the branch cannot be re-implemented slightly differently elsewhere.
        """
        targets = list(explicit or self.default_collections)
        if targets:
            return targets
        if getattr(self.settings, "collection_strategy", "shared") == "shared":
            return [self.settings.collection_name]
        logger.warning(
            "read requested with no routed collections under per_project; "
            "refusing to guess — resolve them through CollectionRouter")
        return []

    def collection_identities(self, targets: list[str]) -> dict:
        """What each collection being read IS — never where it sat in the list.

        Provenance is a property of the STORE that answered, so it is derived
        from the store. The previous rule — "index 0 is the project, the rest
        are frameworks" — encoded the router's ordering *preference* as if it
        were a statement of kind, and an explicit multi-project search made it
        wrong for every project but the first.

        A labelling failure must never fail the search: if the router cannot
        answer, fall back to the naming scheme, which still gets the kind right
        and simply says less about the source.
        """
        if self.router is not None:
            try:
                return self.router.identify(targets)
            except Exception:  # noqa: BLE001 — see docstring
                logger.exception(
                    "could not identify the collections being read; "
                    "labelling from the naming scheme instead")
        return {name: identity_from_name(name) for name in targets}

    def search(
        self,
        query: str,
        project_id: str | None = None,
        project_ids: list[str] | None = None,
        top_k: int | None = None,
        score_threshold: float | None = None,
        chunk_types: list[str] | None = None,
        exclude_generated: bool = True,
        allow_unscoped: bool = True,
        collections: list[str] | None = None,
        collection_scoped: bool = False,
    ) -> list[SearchResult]:
        """Search for chunks relevant to the query.

        Args:
            query: Natural language search query.
            project_id: Optional single-project filter.
            project_ids: Optional multi-project filter (union). Takes precedence
                when both are provided. Use this for "search across projects
                A, B, C" without making N separate calls.
            top_k: Number of results (default from config).
            score_threshold: Minimum score (default from config).
            chunk_types: Optional filter on chunk_type (e.g. ["code"],
                ["documentation"]). Used by the layered dev-search pipeline.
            collections: Collections to search. Defaults to the single
                configured collection. Under the per-project model the caller
                (the owner, via :class:`~ragtools.collection_router.CollectionRouter`)
                passes the project's own collection followed by the framework
                corpora it references; results are merged and ranked together,
                so a project sees its dependencies without them being copied
                into its own collection.
            collection_scoped: True when ``collections`` already expresses the
                scope (the per-project model). The ``project_id`` payload filter
                is then omitted — it would be redundant for the project's own
                collection and actively WRONG for a framework corpus, whose
                chunks carry the framework's id, not the project's.
                FILTERING ONLY. It says nothing about what any collection is;
                provenance comes from :meth:`collection_identities`. Conflating
                the two is the defect this flag used to carry.

        Returns:
            List of SearchResult objects in RANK order. Dense-only that is
            descending ``score``; under hybrid ranking it is the fused order,
            and ``score`` is still each hit's cosine (module docstring).
        """
        top_k = top_k or self.settings.top_k
        # Use a None sentinel so an explicit 0.0 disables thresholding (the dev
        # pipeline relies on this to threshold *after* reranking instead of before).
        threshold = self.settings.score_threshold if score_threshold is None else score_threshold

        # Fail-closed scope resolution (S1/A2): a requested-but-empty scope
        # (``[]``, ``[""]``) or a blank id is REFUSED here — it never silently
        # widens to a global search. Resolved before embedding so a bad scope
        # fails fast. ``allow_unscoped`` (default True at this primitive) is what
        # the router/profile layer will tighten to fail closed at the boundary.
        decision = resolve_scope(
            project_id, project_ids, allow_unscoped=allow_unscoped
        )

        query_vector = self.encoder.encode_query(query)

        # Build filter — multi-project is an OR over ``should``; single is a
        # ``must``; an explicitly-unscoped decision applies no project condition.
        must = []
        should = []
        # Under the per-project model the chosen collections ARE the scope, so
        # no project_id condition is added: it is redundant for the project's
        # own collection and would exclude every hit from a framework corpus,
        # whose chunks carry the framework's id rather than the project's.
        if not decision.unscoped and not collection_scoped:
            pids = decision.project_ids
            if len(pids) == 1:
                must.append(
                    FieldCondition(key="project_id", match=MatchValue(value=pids[0]))
                )
            else:
                should = [
                    FieldCondition(key="project_id", match=MatchValue(value=pid))
                    for pid in pids
                ]

        if chunk_types:
            # chunk_type is an OR within itself; combine with project via must.
            must.append(
                Filter(should=[
                    FieldCondition(key="chunk_type", match=MatchValue(value=ct))
                    for ct in chunk_types if ct
                ])
            )

        query_filter = None
        if must or should:
            query_filter = Filter(must=must or None, should=should or None)

        # Over-fetch when excluding generated artifacts so dropping them still
        # leaves ``top_k`` real results (coverage/build mirrors otherwise displace
        # owned source — and can outrank it on code-token queries).
        fetch_limit = (top_k * 3 + 10) if exclude_generated else top_k

        targets = self.resolve_collections(collections)
        if not targets:
            return []

        # Provenance comes from what each collection IS, resolved once for the
        # whole batch. The router's ordering (own collection first) is a ranking
        # preference and says nothing about kind — reading it as one is what
        # told users their own project's code came from a vendored dependency.
        identities = self.collection_identities(targets)

        lexical_query = query_sparse(query) if self.hybrid_enabled() else None
        lexical = {
            c: lexical_query is not None and collection_is_hybrid(self.client, c) is True
            for c in targets
        }
        dense_query = query_vector.tolist()

        if not any(lexical.values()):
            # Dense-only: exactly the pre-3.6.0 path.
            scoped = self._dense_only(targets, dense_query, query_filter,
                                      fetch_limit, threshold, identities)
        elif len(targets) == 1:
            scoped = self._fused_in_engine(targets[0], dense_query, lexical_query,
                                           query_filter, fetch_limit, threshold,
                                           identities)
        else:
            scoped = self._fused_across(targets, lexical, dense_query, lexical_query,
                                        query_filter, fetch_limit, threshold,
                                        identities)

        if exclude_generated:
            from ragtools.source_class import GENERATED, classify_source_class
            scoped = [
                item for item in scoped
                if classify_source_class((item[0].payload or {}).get("file_path", "")) != GENERATED
            ][:top_k]
        else:
            scoped = scoped[:top_k]

        # One mapper, shared with the per-project path — the inline copy that
        # used to live here could (and did) drift from it field by field.
        return [point_to_search_result(p, scope, source, score=cos)
                for p, scope, source, cos in scoped]

    def hybrid_enabled(self) -> bool:
        """Whether this installation asked for hybrid ranking at all."""
        mode = getattr(self.settings, "retrieval_mode", "dense") or "dense"
        return mode.strip().lower() == "hybrid"

    def lexical_collections(self, collections: list[str] | None = None) -> dict:
        """Which of ``collections`` a search would fuse: ``{name: bool | None}``.

        ``None`` is "the engine could not say" (absent collection). Reported by
        status surfaces so it is visible which projects rank hybrid and which
        still answer dense-only until their next rebuild.
        """
        targets = self.resolve_collections(collections)
        return {c: collection_is_hybrid(self.client, c) for c in targets}

    # -- the three ways a search runs ----------------------------------------

    def _dense_only(self, targets, dense_query, query_filter, fetch_limit,
                    threshold, identities) -> list:
        scoped: list = []
        for collection in targets:
            try:
                hits = self.client.query_points(
                    collection_name=collection,
                    query=dense_query,
                    query_filter=query_filter,
                    limit=fetch_limit,
                    score_threshold=threshold,
                    with_payload=True,
                ).points
            except Exception:  # noqa: BLE001
                # A framework corpus that has not been indexed yet must not
                # take down search of the project's own content. A missing
                # collection contributes nothing; it is not an error.
                continue
            identity = identities.get(collection) or identity_from_name(collection)
            scoped.extend((p, identity.scope, identity.source, p.score) for p in hits)

        # Merge across collections: scores are cosine similarities from one
        # shared embedding model, so they are directly comparable. Ties keep
        # their original order, which puts the project's own collection first
        # (the router orders it that way deliberately).
        if len(targets) > 1:
            scoped.sort(key=lambda item: item[3], reverse=True)
        return scoped

    def _fused_in_engine(self, collection, dense_query, lexical_query,
                         query_filter, fetch_limit, threshold, identities) -> list:
        """One hybrid collection: the engine fuses both channels (prefetch + RRF).

        The dense prefetch carries the threshold, as the dense query always
        has; the lexical prefetch has no cosine to threshold on. The fused hits
        come back with their dense vector so each one's cosine can be reported
        as its score and the threshold applied to it (module docstring).
        """
        try:
            hits = self.client.query_points(
                collection_name=collection,
                prefetch=[
                    Prefetch(query=dense_query, filter=query_filter,
                             limit=fetch_limit, score_threshold=threshold),
                    Prefetch(query=lexical_query, using=LEXICAL_VECTOR,
                             filter=query_filter, limit=fetch_limit),
                ],
                query=FusionQuery(fusion=Fusion.RRF),
                limit=2 * fetch_limit,
                with_payload=True,
                with_vectors=[DENSE_VECTOR],
            ).points
        except Exception:  # noqa: BLE001 — same rule as the dense path
            return []
        identity = identities.get(collection) or identity_from_name(collection)
        out = []
        for p in hits:
            cos = _cosine(dense_query, p.vector)
            if cos is not None and cos >= threshold:
                out.append((p, identity.scope, identity.source, cos))
        return out

    def _fused_across(self, targets, lexical, dense_query, lexical_query,
                      query_filter, fetch_limit, threshold, identities) -> list:
        """Several collections, at least one hybrid: fuse the GLOBAL rankings.

        The engine cannot fuse across collections, so the same RRF runs here
        over two global lists: every collection's dense hits merged by cosine
        (comparable — one model, as the dense-only merge has always relied
        on), and the hybrid collections' lexical hits merged by BM25 score.
        A dense-only collection simply contributes nothing to the second list,
        so mixing collection kinds needs no special case. Fusing per-collection
        lists instead would interleave a weak framework corpus 1:1 with the
        project's own hits, which the cosine merge never did.
        """
        dense_hits: list = []
        lexical_hits: list = []
        for collection in targets:
            identity = identities.get(collection) or identity_from_name(collection)
            try:
                for p in self.client.query_points(
                    collection_name=collection, query=dense_query,
                    query_filter=query_filter, limit=fetch_limit,
                    score_threshold=threshold, with_payload=True,
                ).points:
                    dense_hits.append((p, identity.scope, identity.source, p.score, collection))
                if lexical[collection]:
                    for p in self.client.query_points(
                        collection_name=collection, query=lexical_query,
                        using=LEXICAL_VECTOR, query_filter=query_filter,
                        limit=fetch_limit, with_payload=True,
                        with_vectors=[DENSE_VECTOR],
                    ).points:
                        cos = _cosine(dense_query, p.vector)
                        lexical_hits.append((p, identity.scope, identity.source, cos, collection))
            except Exception:  # noqa: BLE001 — same rule as the dense path
                continue

        dense_hits.sort(key=lambda item: item[3], reverse=True)
        lexical_hits.sort(key=lambda item: item[0].score, reverse=True)
        fused = reciprocal_rank_fusion(
            [dense_hits, lexical_hits],
            key=lambda item: (item[4], str(item[0].id)),
            k=ENGINE_RRF_K,
        )
        return [item[:4] for item in fused
                if item[3] is not None and item[3] >= threshold]


def _cosine(query, vector) -> float | None:
    """Cosine of the query to a returned dense vector; ``None`` if absent.

    The engine's score for a fused hit is an RRF value, so the similarity is
    computed from the vector itself. Both sides are unit length in practice
    (the encoder normalizes, the engine normalizes cosine collections on
    write), but the norms are divided out anyway rather than assumed.
    """
    if isinstance(vector, dict):
        vector = vector.get(DENSE_VECTOR)
    if not vector:
        return None
    q = np.asarray(query, dtype=np.float64)
    v = np.asarray(vector, dtype=np.float64)
    denom = float(np.linalg.norm(q) * np.linalg.norm(v))
    if denom == 0.0:
        return None
    return float(np.dot(q, v) / denom)
