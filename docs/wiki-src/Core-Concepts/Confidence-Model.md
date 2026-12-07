# Confidence Model

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |

## What the score is

Each search result carries a cosine similarity score from `all-MiniLM-L6-v2`. Embeddings are normalized at both index time and query time (`normalize_embeddings=True`), so the score is the cosine of the angle between query and chunk — higher means more similar. Only scores at or above the threshold are ever returned.

## Threshold and bands

```mermaid
flowchart TD
    A[cosine score from Qdrant] --> T{score < 0.3?}
    T -- yes --> X[Excluded entirely]
    T -- no --> H{score >= 0.7?}
    H -- yes --> HI[HIGH<br/>ground the answer<br/>cite source files]
    H -- no --> M{score >= 0.5?}
    M -- yes --> MO[MODERATE<br/>use as context<br/>suggest verification]
    M -- no --> LO[LOW<br/>do not over-rely<br/>note low confidence]
```

| Band | Range | User-facing behavior |
|---|---|---|
| **Excluded** | < `RAG_SCORE_THRESHOLD` (default `0.3`) | Not returned (passed to Qdrant as `score_threshold`). |
| **LOW** | `[0.3, 0.5)` | Returned with a `LOW` label. Answers should note this. |
| **MODERATE** | `[0.5, 0.7)` | Returned as context; recommend the user verify. |
| **HIGH** | `>= 0.7` | Ground the answer directly. Cite source files inline. |

The project-context pipeline (`search_project_context`) adds a small priority bonus by `chunk_type` (`retrieval/rerank.py`); there the band is computed from the adjusted score, and the output shows both numbers (`0.62→0.68 reranked`).

## Why these numbers

Chosen empirically against the evaluation harness (`scripts/eval_retrieval.py`) and the fixture questions in `tests/fixtures/eval_questions.json`. The threshold balances recall against noise — below 0.3, results for this model are dominated by generic token overlap rather than topical relevance.

## Consumer contract

The MCP server, the HTTP API and the admin panel's search page all surface the confidence band alongside the raw score. How an agent should phrase answers is set by retrieval rules outside the product code: the repository `CLAUDE.md` asks that LOW-confidence results be noted and that an empty result be reported as "no project-specific local content was available"; the rag Claude Code plugin installs its own retrieval rule into user `CLAUDE.md` files.

## Related

- [Configuration Keys](Reference-Configuration-Keys) — `RAG_SCORE_THRESHOLD`, `RAG_TOP_K`.
- [Indexing Pipeline](Architecture-Indexing-Pipeline).

## Code paths

- `src/ragtools/retrieval/searcher.py` — threshold passed to Qdrant; `_score_to_confidence` assigns the band.
- `src/ragtools/retrieval/formatter.py` — rendering, overall `HIGH/MODERATE/LOW CONFIDENCE` header, bands for reranked scores.
- `src/ragtools/retrieval/rerank.py` — priority bonus for project-context search.
