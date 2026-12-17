"""Cosine vector search over stored ``chunk`` embeddings (AS-06).

ARCHITECTURE.md §4 stage 7 retrieves evidence for a criterion as hybrid BM25 on
``retrieval_hints`` plus a vector leg on the question. This module is the vector
leg: :func:`search_chunks_by_vector` scores every stored chunk embedding for the
requested ``model`` against a query vector and returns the top ``limit`` by
cosine similarity.

Semantics:

* Only chunks whose ``embedding_model == model`` **and** whose ``embedding`` is
  non-null are considered; other models and unembedded chunks are skipped.
* Keyset paging by ``chunk.id`` ascending, ``batch_size`` rows per page; memory
  is one page plus the top-``limit`` heap. Optional ``entity_id`` restricts the
  corpus through the chunk's snapshot, as in :mod:`core.keyword_search`; only
  chunks of the latest snapshot per page are read (EQ-03 rank 2).
* Scores are cosine similarity; a stored zero-norm vector scores ``0.0``.
* A query vector that is empty, non-numeric, non-finite or zero-norm raises
  :class:`ValueError`; so does any stored vector whose dimension differs from the
  query, naming the chunk id (never its text). ``limit`` or ``batch_size`` below
  1 and an empty ``model`` raise before scanning.
* Ties break by ``chunk_id`` ascending; ``limit`` below the corpus size keeps the
  lowest ids among equal scores.
* ``furniture_last`` (CR-349) orders chunks of consent, login and job pages
  (``is_deferred_link`` of the snapshot's ``final_url``) after all others, before
  the ``limit`` cut; scores are unchanged. Off by default.

Caller: :func:`core.retrieve.retrieve_evidence` runs this as the vector leg of
hybrid retrieval. That module's ``embedder`` argument is unwired by design until
the later ``landscape assess`` row passes an embedder. pgvector and a vector
index are later work: this is an O(entity corpus) scan in keyset batches.
"""

from __future__ import annotations

import heapq
import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any, Final

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Session, aliased

from core.chunk_store import ChunkRow, present_chunk
from core.links import is_deferred_link
from core.snapshot_store import SnapshotRow, latest_snapshot_ids

DEFAULT_BATCH_SIZE: Final = 500


@dataclass(frozen=True)
class VectorHit:
    chunk_id: int
    snapshot_id: int
    seq: int
    score: float
    heading_path: tuple[str, ...]
    furniture: bool = False  # set only with ``furniture_last``


def search_chunks_by_vector(
    engine: Engine,
    query_vector: Sequence[float],
    *,
    model: str,
    limit: int,
    entity_id: int | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    furniture_last: bool = False,
) -> list[VectorHit]:
    """Return up to ``limit`` chunks by cosine score, score desc then chunk_id asc.

    With ``furniture_last``, consent, login and job pages follow all other pages (CR-349)."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit must be an integer >= 1")
    if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
        raise ValueError("batch_size must be an integer >= 1")
    if not isinstance(model, str) or not model.strip() or "\r" in model or "\n" in model:
        raise ValueError("model must be a non-blank single-line string")
    if entity_id is not None and (
        isinstance(entity_id, bool) or not isinstance(entity_id, int) or entity_id < 1
    ):
        raise ValueError("entity_id must be None or an integer >= 1")
    if not isinstance(furniture_last, bool):
        raise ValueError("furniture_last must be a bool")
    query, query_norm = _query_vector(query_vector)

    heap: list[tuple[bool, float, int, VectorHit]] = []
    with Session(engine) as session:
        for page in _pages(session, entity_id, model, batch_size, with_url=furniture_last):
            for row in page:
                # The JSON column stores Python None as JSON ``null``, which is
                # not SQL NULL on SQLite, so unembedded rows are skipped here.
                if row.embedding is None:
                    continue
                vector = _stored_vector(row.embedding, row.id)
                if len(vector) != len(query):
                    raise ValueError(
                        f"embedding dimension mismatch for chunk id {row.id}: "
                        f"stored {len(vector)}, query {len(query)}"
                    )
                score = _cosine(query, query_norm, vector)
                hit = VectorHit(
                    chunk_id=row.id,
                    snapshot_id=row.snapshot_id,
                    seq=row.seq,
                    score=score,
                    heading_path=tuple(row.heading_path or ()),
                    furniture=furniture_last and is_deferred_link(row.final_url),
                )
                # Min-heap on (ordinary page, score, -id): the root is the worst hit kept.
                item = (not hit.furniture, score, -row.id, hit)
                if len(heap) < limit:
                    heapq.heappush(heap, item)
                elif item[:3] > heap[0][:3]:
                    heapq.heapreplace(heap, item)
    return [item[3] for item in sorted(heap, key=lambda item: item[:3], reverse=True)]


def _vector_with_norm(values: Sequence[float]) -> tuple[Sequence[float], float]:
    norm = math.hypot(*values)
    if norm == 0.0:
        return values, 0.0
    if not math.isfinite(norm):
        scale = max(abs(value) for value in values)
        scaled = [value / scale for value in values]
        return scaled, math.hypot(*scaled)
    return values, norm


def _query_vector(query_vector: Sequence[float]) -> tuple[Sequence[float], float]:
    if isinstance(query_vector, (str, bytes, bytearray)) or not isinstance(query_vector, Sequence):
        raise ValueError("query_vector must be a non-empty sequence of finite numbers")
    values: list[float] = []
    for value in query_vector:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("query_vector must contain only finite numbers")
        try:
            number = float(value)
        except OverflowError as exc:
            raise ValueError("query_vector must contain only finite numbers") from exc
        if not math.isfinite(number):
            raise ValueError("query_vector must contain only finite numbers")
        values.append(number)
    if not values:
        raise ValueError("query_vector must be non-empty")
    scaled, norm = _vector_with_norm(values)
    if norm == 0.0:
        raise ValueError("query_vector must have a non-zero norm")
    return scaled, norm


def _stored_vector(value: Any, chunk_id: int) -> list[float]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"chunk id {chunk_id} has no usable embedding vector")
    vector: list[float] = []
    for element in value:
        if isinstance(element, bool) or not isinstance(element, (int, float)):
            raise ValueError(f"chunk id {chunk_id} has a malformed embedding vector")
        try:
            number = float(element)
        except OverflowError as exc:
            raise ValueError(f"chunk id {chunk_id} has a malformed embedding vector") from exc
        if not math.isfinite(number):
            raise ValueError(f"chunk id {chunk_id} has a malformed embedding vector")
        vector.append(number)
    return vector


def _cosine(query: Sequence[float], query_norm: float, vector: Sequence[float]) -> float:
    scaled_vector, norm = _vector_with_norm(vector)
    if norm == 0.0:
        return 0.0
    score = math.fsum(
        (left / query_norm) * (right / norm)
        for left, right in zip(query, scaled_vector, strict=True)
    )
    return max(-1.0, min(1.0, score))


def _pages(
    session: Session, entity_id: int | None, model: str, batch_size: int, *, with_url: bool = False
) -> Iterator[Sequence[Any]]:
    stmt = sa.select(
        ChunkRow.id,
        ChunkRow.snapshot_id,
        ChunkRow.seq,
        ChunkRow.heading_path,
        ChunkRow.embedding,
    ).where(ChunkRow.embedding_model == model)
    # EQ-03 rank 2: only chunks of the latest snapshot per page (and entity, if given).
    stmt = stmt.where(ChunkRow.snapshot_id.in_(latest_snapshot_ids(entity_id)), present_chunk())
    if with_url:  # aliased, so the subquery above does not correlate to this join
        page_of = aliased(SnapshotRow)
        stmt = stmt.add_columns(page_of.final_url).join(page_of, page_of.id == ChunkRow.snapshot_id)
    last_id = 0
    while True:
        page = session.execute(
            stmt.where(ChunkRow.id > last_id).order_by(ChunkRow.id).limit(batch_size)
        ).fetchall()
        if not page:
            return
        yield page
        last_id = page[-1].id
