"""Hybrid search: a lexical (BM25) channel fused with the dense one (3.6.0, #29).

What must be true, and what each group below proves:

* New collections carry the sparse vector ``bm25`` beside the UNCHANGED
  unnamed dense vector; an existing dense-only collection is never altered.
* Writes work into both kinds of collection without the caller knowing which.
* A search fuses only where the collection carries ``bm25`` and the config asks
  for hybrid — inside the engine for one collection, by RRF over the global
  rankings for several, and a mix of both kinds works.
* ``score`` stays the dense cosine; the threshold and confidence labels apply
  to it exactly as before, so a fused result never carries an RRF number.
* The Knowledge Map reads a hybrid collection's dense vector.

All on the in-memory engine (``Settings.get_memory_client()``).
"""

from __future__ import annotations

import math

import numpy as np
import pytest
from qdrant_client import models

from ragtools.config import Settings
from ragtools.indexing.indexer import chunks_to_points, ensure_collection, upsert_points
from ragtools.models import Chunk
from ragtools.retrieval import fusion
from ragtools.retrieval.searcher import Searcher

DIM = 4
QUERY = "DEC-015"
QVEC = [1.0, 0.0, 0.0, 0.0]


def _vec(cos: float) -> list[float]:
    """A unit vector whose cosine to QVEC is ``cos``."""
    return [cos, math.sqrt(max(0.0, 1.0 - cos * cos)), 0.0, 0.0]


class _Encoder:
    """Maps known texts to fixed vectors; the query always encodes to QVEC."""

    dimension = DIM

    def __init__(self, table: dict[str, list[float]]):
        self.table = table

    def encode_query(self, query):
        return np.asarray(QVEC, dtype=np.float32)

    def encode_batch(self, texts):
        return np.asarray([self.table[t] for t in texts], dtype=np.float32)


def _chunk(pid: str, path: str, text: str, i: int = 0) -> Chunk:
    from ragtools.chunking.common import make_chunk_id

    return Chunk(chunk_id=make_chunk_id(pid, path, i), project_id=pid, file_path=path,
                 chunk_index=i, text=text, raw_text=text, headings=["H"])


#: (file, text, cosine to the query). C is the lexical match the dense
#: ranking puts third; E matches lexically but is semantically below 0.3.
DOCS = [
    ("p/a.md", "general approval workflow overview", 0.90),
    ("p/b.md", "approval steps and owners", 0.80),
    ("p/c.md", "order DEC-015 approval details", 0.50),
    ("p/e.md", "DEC-015 appears in an unrelated table", 0.10),
]


def _index(client, name: str, docs, pid: str = "p", *, hybrid: bool = True):
    if hybrid:
        ensure_collection(client, name, DIM)
    else:  # the layout every collection had before 3.6.0
        client.create_collection(name, vectors_config=models.VectorParams(
            size=DIM, distance=models.Distance.COSINE))
    chunks = [_chunk(pid, path, text) for path, text, _ in docs]
    emb = np.asarray([_vec(c) for _, _, c in docs], dtype=np.float32)
    upsert_points(client, name, chunks_to_points(chunks, emb, "h"))


class _Spy:
    """Records every query_points call so a test can see HOW a search ran."""

    def __init__(self, client):
        self._client = client
        self.calls: list[dict] = []

    def query_points(self, **kw):
        self.calls.append(kw)
        return self._client.query_points(**kw)

    def __getattr__(self, name):
        return getattr(self._client, name)


def _search(client, collections, *, mode="hybrid", threshold=None, top_k=10, query=QUERY):
    settings = Settings(retrieval_mode=mode)
    spy = _Spy(client)
    searcher = Searcher(client=spy, encoder=_Encoder({}), settings=settings,
                        collections=collections)
    results = searcher.search(query, top_k=top_k, score_threshold=threshold,
                              exclude_generated=False, collection_scoped=True)
    return results, spy.calls


# --- the lexical vector ------------------------------------------------------


def test_identifiers_are_indexed_every_way_a_query_spells_them():
    toks = fusion.tokenize("DEC-015 set_project_mode setProjectMode owner.py")
    for t in ("dec-015", "dec", "015", "set_project_mode", "setprojectmode",
              "set", "project", "mode", "owner.py", "owner"):
        assert t in toks
    assert "the" not in fusion.tokenize("the plan")


def test_non_latin_text_is_tokenised():
    assert fusion.tokenize("الخدمة تعمل") == ["الخدمة", "تعمل"]


def test_term_ids_are_deterministic_and_32_bit():
    # Python's hash() is salted per process; this must not be.
    assert fusion.term_id("dec-015") == fusion.term_id("dec-015")
    assert 0 <= fusion.term_id("anything") < 2 ** 32


def test_document_values_saturate_with_term_frequency():
    once = fusion.document_sparse("alpha beta")
    many = fusion.document_sparse("alpha alpha alpha alpha beta")
    a = fusion.term_id("alpha")
    v1 = once.values[once.indices.index(a)]
    v4 = many.values[many.indices.index(a)]
    assert v1 < v4 < fusion.BM25_K1 + 1


def test_a_query_with_no_indexable_token_has_no_lexical_channel():
    assert fusion.query_sparse("the of a") is None
    q = fusion.query_sparse("DEC-015 DEC-015")
    assert q.values == [1.0] * len(q.indices)


# --- collection layout and writes -------------------------------------------


def test_a_new_collection_carries_bm25_beside_the_unchanged_dense_vector():
    client = Settings.get_memory_client()
    ensure_collection(client, "c", DIM)
    params = client.get_collection("c").config.params
    assert isinstance(params.vectors, models.VectorParams)  # still the unnamed default
    assert params.vectors.size == DIM
    assert params.sparse_vectors[fusion.LEXICAL_VECTOR].modifier == models.Modifier.IDF
    assert fusion.collection_is_hybrid(client, "c") is True


def test_an_existing_dense_only_collection_is_never_altered():
    client = Settings.get_memory_client()
    client.create_collection("old", vectors_config=models.VectorParams(
        size=DIM, distance=models.Distance.COSINE))
    ensure_collection(client, "old", DIM)
    assert not client.get_collection("old").config.params.sparse_vectors
    assert fusion.collection_is_hybrid(client, "old") is False


def test_unknown_is_not_no():
    assert fusion.collection_is_hybrid(Settings.get_memory_client(), "absent") is None


def test_writes_land_in_both_kinds_of_collection():
    client = Settings.get_memory_client()
    _index(client, "new", DOCS)
    _index(client, "old", DOCS, hybrid=False)

    new = client.scroll("new", limit=10, with_vectors=True)[0]
    assert all(set(p.vector) == {"", fusion.LEXICAL_VECTOR} for p in new)
    c_point = next(p for p in new if p.payload["file_path"] == "p/c.md")
    assert fusion.term_id("dec-015") in c_point.vector[fusion.LEXICAL_VECTOR].indices

    old = client.scroll("old", limit=10, with_vectors=True)[0]
    assert len(old) == len(DOCS)
    assert all(isinstance(p.vector, list) and len(p.vector) == DIM for p in old)


# --- search ------------------------------------------------------------------


def test_a_hybrid_collection_fuses_inside_the_engine_and_promotes_the_lexical_match():
    client = Settings.get_memory_client()
    _index(client, "h", DOCS)

    dense, _ = _search(client, ["h"], mode="dense")
    assert dense[0].file_path == "p/a.md"

    hybrid, calls = _search(client, ["h"])
    assert hybrid[0].file_path == "p/c.md", [r.file_path for r in hybrid]
    assert len(calls) == 1 and calls[0].get("prefetch"), "fusion did not run in the engine"
    assert isinstance(calls[0]["query"], models.FusionQuery)


def test_score_stays_the_cosine_and_the_threshold_and_labels_apply_to_it():
    client = Settings.get_memory_client()
    _index(client, "h", DOCS)
    results, _ = _search(client, ["h"])
    by_file = {r.file_path: r for r in results}

    # The lexical-only match below the threshold is NOT admitted.
    assert "p/e.md" not in by_file
    assert all(r.score >= 0.3 for r in results)
    # score is the cosine, not an RRF value (RRF of the top hit would be 0.75).
    assert by_file["p/c.md"].score == pytest.approx(0.50, abs=1e-5)
    assert by_file["p/a.md"].score == pytest.approx(0.90, abs=1e-5)
    assert by_file["p/c.md"].confidence == "MODERATE"
    assert by_file["p/a.md"].confidence == "HIGH"


def test_threshold_zero_admits_the_weak_lexical_match():
    client = Settings.get_memory_client()
    _index(client, "h", DOCS)
    results, _ = _search(client, ["h"], threshold=0.0)
    e = next(r for r in results if r.file_path == "p/e.md")
    assert e.score == pytest.approx(0.10, abs=1e-5) and e.confidence == "LOW"


def test_a_pre_3_6_collection_still_answers_dense_only():
    client = Settings.get_memory_client()
    _index(client, "old", DOCS, hybrid=False)
    results, calls = _search(client, ["old"])
    assert [r.file_path for r in results] == ["p/a.md", "p/b.md", "p/c.md"]
    assert all(not c.get("prefetch") for c in calls)
    assert results[0].score == pytest.approx(0.90, abs=1e-5)


def test_dense_mode_never_fuses_even_on_a_hybrid_collection():
    client = Settings.get_memory_client()
    _index(client, "h", DOCS)
    results, calls = _search(client, ["h"], mode="dense")
    assert all(not c.get("prefetch") and c.get("using") is None for c in calls)
    assert [r.file_path for r in results] == ["p/a.md", "p/b.md", "p/c.md"]


def test_a_query_with_no_lexical_token_runs_dense():
    client = Settings.get_memory_client()
    _index(client, "h", DOCS)
    _results, calls = _search(client, ["h"], query="the of")
    assert all(not c.get("prefetch") for c in calls)


def test_a_search_spanning_hybrid_and_dense_only_collections():
    client = Settings.get_memory_client()
    _index(client, "proj_h", DOCS)
    _index(client, "fw_old", [("fw/x.md", "framework reference page", 0.95)],
           pid="fw", hybrid=False)

    results, calls = _search(client, ["proj_h", "fw_old"])
    files = [r.file_path for r in results]
    # Global dense ranking: x(0.95) a(0.9) b(0.8) c(0.5); lexical: c, (e dropped).
    # RRF k=1: c = 1/5 + 1/2 = 0.70, x = 0.50, a = 0.33 ...
    assert files[:3] == ["p/c.md", "fw/x.md", "p/a.md"], files
    assert "p/e.md" not in files
    # The dense-only collection was never asked a lexical query.
    assert not any(c.get("using") == fusion.LEXICAL_VECTOR and c["collection_name"] == "fw_old"
                   for c in calls)
    assert next(r for r in results if r.file_path == "fw/x.md").score == pytest.approx(0.95, abs=1e-5)


def test_a_search_spanning_only_dense_collections_is_the_old_cosine_merge():
    client = Settings.get_memory_client()
    _index(client, "a_old", DOCS[:2], hybrid=False)
    _index(client, "b_old", [("fw/x.md", "framework reference page", 0.85)],
           pid="fw", hybrid=False)
    results, _ = _search(client, ["a_old", "b_old"])
    assert [r.file_path for r in results] == ["p/a.md", "fw/x.md", "p/b.md"]


def test_a_missing_collection_in_a_hybrid_search_contributes_nothing():
    client = Settings.get_memory_client()
    _index(client, "h", DOCS)
    results, _ = _search(client, ["h", "fw_not_indexed_yet"])
    assert results and results[0].file_path == "p/c.md"


def test_lexical_collections_reports_each_kind():
    client = Settings.get_memory_client()
    _index(client, "h", DOCS)
    _index(client, "old", DOCS, hybrid=False)
    s = Searcher(client=client, encoder=_Encoder({}), settings=Settings())
    assert s.lexical_collections(["h", "old", "absent"]) == {"h": True, "old": False, "absent": None}


# --- the Knowledge Map -------------------------------------------------------


def test_the_map_reads_the_dense_vector_of_a_hybrid_collection():
    from ragtools.service.vector_space import extract_vector, probe_space

    client = Settings.get_memory_client()
    _index(client, "h", DOCS)
    _index(client, "old", DOCS, hybrid=False)

    hybrid = probe_space(client, "h")
    legacy = probe_space(client, "old")
    assert not hybrid.unusable and not hybrid.error, hybrid
    assert hybrid.vector_name == "" and hybrid.dimension == DIM
    # One space: the two kinds of collection draw on the same map.
    assert (hybrid.vector_name, hybrid.dimension) == (legacy.vector_name, legacy.dimension)

    record = client.scroll("h", limit=1, with_vectors=True)[0][0]
    assert isinstance(record.vector, dict)
    vec = extract_vector(record.vector, hybrid.vector_name)
    assert vec is not None and len(vec) == DIM
