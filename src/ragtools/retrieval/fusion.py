"""The lexical channel and how it is fused with the dense one (3.6.0, #29).

Two halves, used by indexing and by search alike so the two can never disagree:

**The lexical (BM25) sparse vector.** Computed HERE, in our own code, rather
than by the engine's ``models.Document(model="qdrant/bm25")`` inference. That
inference was measured on the pinned range (qdrant-client 1.14.3 and 1.16.2
against Qdrant 1.15.5): it needs ``fastembed`` on 1.14.x even against a server,
and needs it on every version in embedded mode. Computing the vector ourselves
needs no new dependency and behaves the same on every backend and client
version. What we compute is the BM25 *term-frequency* half; the *IDF* half is
the engine's ``Modifier.IDF`` on the sparse vector config, which embedded mode
implements with the same formula as the server.

* Tokens: NFKC + casefold, ``\\w+`` runs (Unicode-aware, so Arabic is
  tokenised), compounds joined by ``-`` or ``.`` kept whole (``dec-015``,
  ``v3.6.0``, ``owner.py``) AND split, ``snake_case`` / ``camelCase`` split
  into parts as well as kept whole. Identifiers are the reason this channel
  exists, so they are indexed every way a query might spell them.
* Term id: the first 4 bytes of BLAKE2b of the UTF-8 token — deterministic
  across processes and platforms (Python's ``hash`` is salted per process).
* Document value: BM25 saturation ``tf*(k1+1) / (tf + k1*(1-b+b*len/avg))``.
  Query value: ``1.0`` per distinct term. No stemming: identifiers must match
  exactly, and a stemmer would be a new dependency.

**Rank fusion.** :func:`reciprocal_rank_fusion` fuses ranked lists by rank only.
Inside one collection the ENGINE fuses (Query API prefetch + ``Fusion.RRF``);
this function is the same operation for a search spanning several collections,
which no engine query can do. :data:`ENGINE_RRF_K` is the constant Qdrant 1.15
uses (its top-ranked item contributes ``1/2``), so a fused list means the same
thing whether one collection or several answered.
"""

from __future__ import annotations

import hashlib
import logging
import re
import unicodedata
from collections import Counter
from typing import Callable, Hashable, Iterable, Optional, Sequence

logger = logging.getLogger("ragtools.retrieval.fusion")

#: Name of the sparse vector a hybrid collection carries. The dense vector
#: stays the collection's unnamed default vector, exactly as before 3.6.0, so
#: every reader of that vector keeps working.
LEXICAL_VECTOR = "bm25"

#: The key of the unnamed default (dense) vector in a named-vector dict.
DENSE_VECTOR = ""

#: Qdrant 1.15's RRF: ``1 / (rank + 2)`` with a 0-based rank, i.e. ``k = 1``
#: in this module's ``1 / (k + rank + 1)``. Measured on the pinned engine:
#: the top item of one list scores 0.5, of both lists 1.0.
ENGINE_RRF_K = 1

#: BM25 parameters (the usual defaults, and those of the ``qdrant/bm25`` model
#: the 3.6.0 spike measured). ``AVG_DOC_TOKENS`` is a constant rather than a
#: corpus statistic so a vector never depends on what else was indexed.
BM25_K1 = 1.2
BM25_B = 0.75
AVG_DOC_TOKENS = 256

#: A token longer than this is a hash, a blob or minified code, not a word
#: anyone searches for.
_MAX_TOKEN_LEN = 64

_COMPOUND = re.compile(r"\w+(?:[-.]\w+)*", re.UNICODE)
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")

#: Function words that would otherwise dominate term frequency. English only:
#: the corpus's other language (Arabic) gets no removal rather than a guess.
_STOPWORDS = frozenset("""
a an and are as at be but by for from has have if in into is it its of on or
so than that the their then there these they this to was were will with what
when where which who why how do does did not no can could should would i you
we he she them our your my me us
""".split())


def tokenize(text: str) -> list[str]:
    """Lexical tokens of ``text``, in order, duplicates kept (they are the TF)."""
    if not text:
        return []
    text = unicodedata.normalize("NFKC", text)
    out: list[str] = []
    for match in _COMPOUND.finditer(text):
        raw = match.group(0)
        pieces = re.split(r"[-.]", raw)
        if len(pieces) > 1:
            out.append(raw.casefold())
        for piece in pieces:
            subs = [s for s in piece.split("_") if s]
            if len(subs) > 1 or (subs and subs[0] != piece):
                out.append(piece.casefold())
            for sub in subs:
                camel = _CAMEL.findall(sub) if sub.isascii() else []
                if len(camel) > 1:
                    out.append(sub.casefold())
                    out.extend(c.casefold() for c in camel)
                else:
                    out.append(sub.casefold())
    return [t for t in out if _keep(t)]


def _keep(token: str) -> bool:
    if len(token) > _MAX_TOKEN_LEN or token in _STOPWORDS:
        return False
    return len(token) > 1 or token.isdigit()


def term_id(token: str) -> int:
    """Deterministic 32-bit id of a token (Qdrant sparse indices are uint32)."""
    return int.from_bytes(hashlib.blake2b(token.encode("utf-8"), digest_size=4).digest(), "little")


def _terms(tokens: Sequence[str]) -> dict[int, int]:
    counts: dict[int, int] = {}
    for token, tf in Counter(tokens).items():
        tid = term_id(token)
        # Two tokens hashing to one id (rare at 2**32) share a term: sum them.
        counts[tid] = counts.get(tid, 0) + tf
    return counts


def document_sparse(text: str):
    """BM25 term-frequency sparse vector for an indexed chunk.

    Returns a ``models.SparseVector``; it may be empty (a chunk with no
    indexable token), which the engine stores as "no lexical terms".
    """
    from qdrant_client.models import SparseVector

    tokens = tokenize(text)
    norm = BM25_K1 * (1 - BM25_B + BM25_B * len(tokens) / AVG_DOC_TOKENS)
    terms = _terms(tokens)
    indices = sorted(terms)
    values = [terms[i] * (BM25_K1 + 1) / (terms[i] + norm) for i in indices]
    return SparseVector(indices=indices, values=values)


def query_sparse(text: str):
    """Sparse query vector: weight 1.0 per distinct term (the engine adds IDF).

    Returns ``None`` when the query has no indexable token — a lexical channel
    with nothing to match must be skipped, not sent empty.
    """
    from qdrant_client.models import SparseVector

    indices = sorted(_terms(tokenize(text)))
    if not indices:
        return None
    return SparseVector(indices=indices, values=[1.0] * len(indices))


def collection_is_hybrid(client, name: str) -> Optional[bool]:
    """Does collection ``name`` carry the lexical sparse vector?

    Decided per collection from what the engine reports, never assumed: a
    collection built before 3.6.0 has no sparse vector and is searched
    dense-only. ``None`` means the engine could not answer (absent collection,
    unreachable engine) — unknown, not "no".
    """
    try:
        params = client.get_collection(name).config.params
    except Exception:  # noqa: BLE001 — unknown is an answer here
        return None
    sparse = getattr(params, "sparse_vectors", None) or {}
    return LEXICAL_VECTOR in sparse


def rrf_scores(
    ranked_lists: Iterable[Sequence],
    *,
    key: Callable[[object], Hashable],
    k: int = ENGINE_RRF_K,
) -> dict:
    """Reciprocal-rank-fusion score per item id: sum of ``1 / (k + rank + 1)``.

    ``rank`` is 0-based within each list. An item appearing in several lists
    accumulates their terms.
    """
    scores: dict = {}
    for lst in ranked_lists:
        for rank, item in enumerate(lst):
            kid = key(item)
            scores[kid] = scores.get(kid, 0.0) + 1.0 / (k + rank + 1)
    return scores


def reciprocal_rank_fusion(
    ranked_lists: Iterable[Sequence],
    *,
    key: Callable[[object], Hashable],
    k: int = ENGINE_RRF_K,
) -> list:
    """Fuse ranked lists by RRF and return one deduped, ordered list of items.

    The same logical item in several lists (same ``key``) fuses into a single
    entry (the first occurrence is kept). Ordering is by descending RRF score;
    ties break by first appearance (stable), so the result is deterministic.
    """
    lists = [list(lst) for lst in ranked_lists]
    scores = rrf_scores(lists, key=key, k=k)

    first: dict = {}
    for lst in lists:
        for item in lst:
            kid = key(item)
            if kid not in first:
                first[kid] = item

    return sorted(first.values(), key=lambda it: scores[key(it)], reverse=True)
