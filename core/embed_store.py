"""Fill ``chunk.embedding`` for pending chunks (IX-01, ARCHITECTURE.md §6 Index).

:func:`embed_pending_chunks` embeds every chunk whose ``embedding_model`` is NULL
or differs from ``model``. Production caller: ``landscape index`` (IX-02).

Semantics:

* Keyset paging by ``chunk.id`` ascending, ``batch_size`` rows per page; one
  ``embed`` call and one transaction per batch. Memory is bounded to one batch
  of texts and vectors.
* With ``scope_id`` (SITE-710) chunks of pages that belong to an entity of another scope are not
  pending: ``index`` embeds one scope per run. Pages without an entity belong to no scope and are
  embedded.
* ``limit`` caps the total chunks embedded (None = all).
* The embedder must return one vector per text, and every vector in a run must
  share one non-zero dimension of finite floats; otherwise
  :class:`EmbedStoreError` names the batch's chunk ids (never text). A failing
  batch — including an ``EmbeddingError`` from the embedder — writes nothing;
  earlier batches stay committed.
* Vectors are stored as a JSON list of floats; the pgvector type and migrations
  are later items.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Final

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from adapters.embedding import Embedder
from core.chunk_store import ChunkRow, present_chunk
from core.entity_store import Entity
from core.snapshot_store import SnapshotRow

DEFAULT_BATCH_SIZE: Final = 64


class EmbedStoreError(RuntimeError):
    """The embedder's output cannot be stored; names chunk ids, never text."""


def _validate_non_blank_line(value: str, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-blank string")
    if "\r" in value or "\n" in value:
        raise ValueError(f"{name} must not contain CR or LF characters")


def _validate_positive_int(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be an integer >= 1")


def _validate_optional_non_negative_int(value: int | None, name: str) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be an integer >= 0 or None")


def _of_other_scopes(scope_id: str) -> sa.ColumnElement[bool]:
    """Whether a chunk's page belongs to an entity of another scope than ``scope_id``."""
    return ChunkRow.snapshot_id.in_(
        sa.select(SnapshotRow.id)
        .join(Entity, Entity.id == SnapshotRow.entity_id)
        .where(Entity.scope_id != scope_id)
    )


def pending_chunks(
    model: str, scope_id: str | None = None, *, other_scopes: bool = False
) -> sa.ColumnElement[bool]:
    """Whether a chunk lacks a ``model`` embedding and is not of another scope than ``scope_id``;
    with ``other_scopes``, only those of another scope. An old chunk kept for a citation is never
    pending: no search reads it."""
    _validate_non_blank_line(model, "model")
    if scope_id is not None:
        _validate_non_blank_line(scope_id, "scope_id")
    if not isinstance(other_scopes, bool):
        raise ValueError("other_scopes must be a bool")
    clauses = [
        sa.or_(ChunkRow.embedding_model.is_(None), ChunkRow.embedding_model != model),
        present_chunk(),
    ]
    if scope_id is not None:
        other = _of_other_scopes(scope_id)
        clauses.append(other if other_scopes else ~other)
    return sa.and_(*clauses)


@dataclass(frozen=True)
class EmbedStats:
    embedded: int
    batches: int


def embed_pending_chunks(
    engine: Engine,
    embedder: Embedder,
    *,
    model: str,
    batch_size: int = DEFAULT_BATCH_SIZE,
    limit: int | None = None,
    scope_id: str | None = None,
) -> EmbedStats:
    """Embed chunks lacking a ``model`` embedding; return counts."""
    _validate_positive_int(batch_size, "batch_size")
    _validate_optional_non_negative_int(limit, "limit")
    _validate_non_blank_line(model, "model")
    if scope_id is not None:
        _validate_non_blank_line(scope_id, "scope_id")
    if not callable(getattr(embedder, "embed", None)):
        raise ValueError("embedder must provide a callable embed method")

    embedded = 0
    batches = 0
    last_id = 0
    dim: int | None = None
    pending = pending_chunks(model, scope_id)
    while limit is None or embedded < limit:
        size = batch_size if limit is None else min(batch_size, limit - embedded)
        with Session(engine) as session, session.begin():
            page = session.execute(
                sa.select(ChunkRow.id, ChunkRow.text)
                .where(pending, ChunkRow.id > last_id)
                .order_by(ChunkRow.id)
                .limit(size)
            ).all()
            if not page:
                break
            ids = [row.id for row in page]
            vectors = embedder.embed([row.text for row in page])
            dim = _validate(vectors, ids, dim)
            for chunk_id, vector in zip(ids, vectors, strict=True):
                session.execute(
                    sa.update(ChunkRow)
                    .where(ChunkRow.id == chunk_id)
                    .values(embedding=[float(x) for x in vector], embedding_model=model)
                )
        embedded += len(ids)
        batches += 1
        last_id = ids[-1]
    return EmbedStats(embedded=embedded, batches=batches)


def _validate(vectors: object, ids: list[int], dim: int | None) -> int:
    span = f"chunk ids {ids[0]}..{ids[-1]} ({len(ids)} chunks)"
    if not isinstance(vectors, list) or len(vectors) != len(ids):
        got = len(vectors) if isinstance(vectors, list) else type(vectors).__name__
        raise EmbedStoreError(f"embedder returned {got} vectors for {span}")
    for chunk_id, vector in zip(ids, vectors, strict=True):
        if not isinstance(vector, list) or not vector:
            raise EmbedStoreError(f"empty or non-list vector for chunk id {chunk_id} in {span}")
        if dim is None:
            dim = len(vector)
        if len(vector) != dim:
            raise EmbedStoreError(
                f"vector for chunk id {chunk_id} has dimension {len(vector)}, expected {dim}"
            )
        for x in vector:
            if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
                raise EmbedStoreError(f"non-finite or non-numeric value for chunk id {chunk_id}")
    assert dim is not None
    return dim
