"""Evidence retrieval for one entity × criterion (AS-02, AS-06).

Query rule (:func:`build_query`): the criterion's ``retrieval_hints`` in their
declared order, followed by its ``question``, joined with single spaces. BM25
tokenisation then treats repeated terms once (see :mod:`core.keyword_search`).

:func:`retrieve_evidence` has these shapes:

* ``embedder=None`` (default): keyword-only. It runs
  :func:`core.keyword_search.search_chunks` for the entity with ``limit=k``,
  keeps the first ``n`` hits in hit (score) order and loads their texts in one
  query, returning the ``(chunk_id, text)`` pairs that
  :func:`core.assess.extract_criterion` takes.
* ``embedder`` given: hybrid. It embeds the criterion ``question`` once, runs the
  keyword leg on :func:`build_query` and the vector leg
  (:func:`core.vector_search.search_chunks_by_vector`, stored embeddings for
  ``model``) with ``limit=k`` each, fuses them by reciprocal-rank fusion
  (``k_rrf=60``, ties by ``chunk_id`` ascending) and cuts to ``n``.

Site furniture (CR-349): chunks of consent/privacy, login/account and job pages
(:func:`core.links.is_deferred_link`) come after every other matching chunk in both legs
(before the ``k`` cut) and after fusion; they are never dropped. A criterion whose
:func:`build_query` names such a subject (:func:`core.links.names_deferred_subject`) is
exempt: nothing is ranked down for it. A reranker still orders its pool freely.

Function words (IX-06): in the keyword leg, chunks that share only function words ("the", "in")
with the query come after every chunk that shares a content word (before the ``k`` cut, within
the CR-349 order); they are never dropped. The vector leg and the fusion do not use this rule.

With ``reranker`` given, the candidate pool (keyword top-``k``, or fused top-``k``
on the hybrid path) is loaded once and reranked on the criterion ``question``;
the result is returned in reranker order (score descending, ties by
``chunk_id`` ascending) cut to ``n``. An out-of-range hit index raises
``ValueError``.

ARCHITECTURE.md §4 stage 7 targets hybrid retrieval (BM25 on hints + vector on
question) → top-k → reranker → top-n; ``k`` is the reranker's candidate pool.

Unwired by design: the production caller is the later ``landscape assess`` CLI row,
which passes an :class:`~adapters.embedding.Embedder`; until then only tests call
the hybrid path. The ``reranker`` argument is likewise unwired until the later
``landscape assess`` reranker row (AS-09). Scale: inherits the O(entity corpus)
scan of ``search_chunks`` and the vector leg (IX-03/AS-06 residuals); the text load
is one query for at most ``2k`` fused ids, and one rerank call over at most ``k``
texts, cut to ``n``.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from adapters.embedding import Embedder, Reranker
from core.assess import ChunkLabel, ChunkNeighbours
from core.chunk_store import ChunkRow
from core.keyword_search import KeywordHit, search_chunks
from core.links import names_deferred_subject
from core.scope_pack import Criterion
from core.snapshot_store import SnapshotRow
from core.vector_search import VectorHit, search_chunks_by_vector

RRF_K: Final = 60


def build_query(criterion: Criterion) -> str:
    """Return ``retrieval_hints`` then ``question``, joined with single spaces."""
    return " ".join([*criterion.retrieval_hints, criterion.question])


def retrieve_evidence(
    engine: Engine,
    criterion: Criterion,
    *,
    entity_id: int,
    n: int = 6,
    k: int = 24,
    embedder: Embedder | None = None,
    model: str | None = None,
    reranker: Reranker | None = None,
) -> list[tuple[int, str]]:
    """Return up to ``n`` ``(chunk_id, text)`` pairs for ``entity_id``, best first.

    With ``embedder`` given, ``model`` selects the stored embedding model
    (default: ``embedder.model``) and both legs are fused by reciprocal-rank
    fusion. Without it, the keyword-only AS-02 path runs and ``model`` is unused.
    With ``reranker`` given, the top-``k`` candidate pool is reranked on the
    criterion ``question`` and cut to ``n``.
    """
    if n < 1:
        raise ValueError("n must be at least 1")
    if k < n:
        raise ValueError("k must be at least n")
    query = build_query(criterion)
    furniture_last = not names_deferred_subject(query)
    if embedder is None:
        hits = search_chunks(
            engine,
            query,
            limit=k,
            entity_id=entity_id,
            furniture_last=furniture_last,
            function_words_last=True,
        )
        if reranker is None:
            return _with_texts(engine, [hit.chunk_id for hit in hits[:n]])
        return _rerank(engine, criterion, [hit.chunk_id for hit in hits], reranker=reranker, n=n)

    resolved_model = model if model is not None else embedder.model
    if not resolved_model:
        raise ValueError("model must be non-empty")
    vectors = embedder.embed([criterion.question])
    if len(vectors) != 1:
        raise ValueError("embedder must return exactly one vector for the question")
    keyword_hits = search_chunks(
        engine,
        query,
        limit=k,
        entity_id=entity_id,
        furniture_last=furniture_last,
        function_words_last=True,
    )
    vector_hits = search_chunks_by_vector(
        engine,
        vectors[0],
        model=resolved_model,
        limit=k,
        entity_id=entity_id,
        furniture_last=furniture_last,
    )
    fused = _fuse(keyword_hits, vector_hits, n=n if reranker is None else k)
    if reranker is None:
        return _with_texts(engine, fused)
    return _rerank(engine, criterion, fused, reranker=reranker, n=n)


def _fuse(keyword: Sequence[KeywordHit], vector: Sequence[VectorHit], *, n: int) -> list[int]:
    """Reciprocal-rank fusion; higher score first, ties by chunk id ascending.

    Hits marked ``furniture`` follow all others, whatever their fused score (CR-349)."""
    scores: dict[int, float] = {}
    for rank, keyword_hit in enumerate(keyword, start=1):
        scores[keyword_hit.chunk_id] = scores.get(keyword_hit.chunk_id, 0.0) + 1.0 / (RRF_K + rank)
    for rank, vector_hit in enumerate(vector, start=1):
        scores[vector_hit.chunk_id] = scores.get(vector_hit.chunk_id, 0.0) + 1.0 / (RRF_K + rank)
    furniture = {hit.chunk_id for hit in keyword if hit.furniture}
    furniture |= {hit.chunk_id for hit in vector if hit.furniture}
    ranked = sorted(scores.items(), key=lambda item: (item[0] in furniture, -item[1], item[0]))
    return [chunk_id for chunk_id, _ in ranked[:n]]


def _rerank(
    engine: Engine,
    criterion: Criterion,
    chunk_ids: Sequence[int],
    *,
    reranker: Reranker,
    n: int,
) -> list[tuple[int, str]]:
    """Load candidate texts once, rerank on the question, return the top ``n``.

    Hits index into the candidate pool; the result is score descending, ties by
    chunk id ascending. An out-of-range index is a malformed response.
    """
    candidates = _with_texts(engine, chunk_ids)
    hits = reranker.rerank(criterion.question, [text for _, text in candidates], top_n=n)
    ranked: list[tuple[float, int, str]] = []
    for hit in hits:
        if not 0 <= hit.index < len(candidates):
            raise ValueError(f"reranker hit index {hit.index} is out of range")
        chunk_id, text = candidates[hit.index]
        ranked.append((hit.score, chunk_id, text))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    return [(chunk_id, text) for _, chunk_id, text in ranked[:n]]


def _with_texts(engine: Engine, ids: Sequence[int]) -> list[tuple[int, str]]:
    if not ids:
        return []
    with Session(engine) as session:
        rows = session.execute(sa.select(ChunkRow.id, ChunkRow.text).where(ChunkRow.id.in_(ids)))
        texts = {row.id: row.text for row in rows}
    return [(chunk_id, texts[chunk_id]) for chunk_id in ids]


def chunk_labels(engine: Engine, ids: Sequence[int]) -> dict[int, ChunkLabel]:
    """Heading path and snapshot ``final_url`` per chunk id for prompt labels (EQ-02,
    EQ-03 rank 4); one query joining chunk to snapshot, empty for no ids."""
    if not ids:
        return {}
    with Session(engine) as session:
        rows = session.execute(
            sa.select(ChunkRow.id, ChunkRow.heading_path, SnapshotRow.final_url)
            .outerjoin(SnapshotRow, SnapshotRow.id == ChunkRow.snapshot_id)
            .where(ChunkRow.id.in_(ids))
        )
        return {
            row.id: ChunkLabel(tuple(row.heading_path or ()), row.final_url or None) for row in rows
        }


def chunk_neighbours(engine: Engine, ids: Sequence[int]) -> dict[int, ChunkNeighbours]:
    """Same-snapshot ``seq-1``/``seq+1`` chunk per id as ``(chunk_id, text)`` (EQ-03 rank 4).

    One self-join query over ``ids`` (at most two neighbour rows each); a chunk at a snapshot
    edge has ``None`` on that side; ids not found are absent; empty for no ids. Production
    caller: ``landscape assess --neighbours`` (``app/cli.py``)."""
    if not ids:
        return {}
    base = sa.orm.aliased(ChunkRow)
    near = sa.orm.aliased(ChunkRow)
    stmt = (
        sa.select(base.id, base.seq, near.id.label("nid"), near.seq.label("nseq"), near.text)
        .join(
            near,
            sa.and_(
                near.snapshot_id == base.snapshot_id,
                near.seq.in_([base.seq - 1, base.seq + 1]),
            ),
        )
        .where(base.id.in_(ids))
    )
    found: dict[int, dict[str, tuple[int, str]]] = {}
    with Session(engine) as session:
        for row in session.execute(stmt):
            side = "before" if row.nseq < row.seq else "after"
            found.setdefault(row.id, {})[side] = (row.nid, row.text)
    return {
        cid: ChunkNeighbours(found.get(cid, {}).get("before"), found.get(cid, {}).get("after"))
        for cid in ids
        if cid in found
    }
