"""Re-chunk stored snapshots from their raw blobs (EQ-06, ARCHITECTURE.md §4 Parse & chunk).

:func:`rechunk_entity` reads each of one entity's ``snapshot`` rows, loads the raw body by its
``sha256`` through ``read_raw`` (the CLI wraps a ``FilesystemBlobStore``, D-005; no fetch),
re-chunks it through ``chunk`` (the CLI wraps the current :func:`~core.parse_chunk.parse_and_chunk`
with the parser of the snapshot's content type) and replaces the snapshot's chunks with
:func:`~core.chunk_store.store_chunks` (one transaction per snapshot). Afterwards
:func:`~core.boilerplate.strip_entity_boilerplate` runs once for the entity, as after a crawl.

Semantics:

* An entity with any chunk referenced by ``evidence.chunk_id`` or ``assessment_retrieval.chunk_id``
  (the only columns holding chunk ids; neither is a foreign key) is refused: nothing is read or
  written and :attr:`RechunkResult.refused` carries the referenced count.
* ``read_raw`` returns ``None`` for a missing blob; ``chunk`` returns ``None`` for a body the parser
  rejects. Both are injected so this module imports nothing from ``adapters`` (GV-01 ratchet).
* Snapshots hidden by :func:`core.snapshot_store.hide_snapshots` (SITE-709) are not read, counted
  or re-chunked; their references still refuse the entity, because the strip reads all its chunks.
* A snapshot whose blob is missing is listed in :attr:`RechunkResult.missing` and keeps its chunks;
  later snapshots are still processed.
* A body the parser rejects (e.g. a non-HTML type) keeps its
  chunks and is listed in :attr:`RechunkResult.parse_errors`; ingest writes no chunks for such a
  body either.
* ``dry_run`` reports as ``chunks_after`` the chunks the current chunker would produce (plus the
  kept chunks of missing/unparsable snapshots) and writes nothing; no strip runs.

Memory bound: snapshot metadata is streamed in id order; one raw body and one parsed document at a
time. Production caller: ``landscape rechunk`` (:func:`app.cli.run_rechunk`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Final

import sqlalchemy as sa
from sqlalchemy import Engine

from core.assessment_store import AssessmentRetrievalRow, EvidenceRow
from core.boilerplate import strip_entity_boilerplate
from core.chunk_store import ChunkRow, store_chunks
from core.chunking import Chunk
from core.snapshot_store import SnapshotRow, not_hidden

STREAM_BATCH_SIZE: Final = 500

ReadRaw = Callable[[str], bytes | None]
"""``digest -> body``, or ``None`` when no blob is stored for the digest."""
ChunkBody = Callable[[bytes, str, str], Iterable[Chunk] | None]
"""``(body, content_type, url) -> chunks``, or ``None`` when the parser rejects the body."""


@dataclass
class RechunkResult:
    """Per-entity outcome of :func:`rechunk_entity`."""

    entity_id: int
    snapshots: int = 0
    chunks_before: int = 0
    chunks_after: int = 0
    stripped: int = 0
    refused: int = 0
    missing: list[int] = field(default_factory=list)
    parse_errors: list[int] = field(default_factory=list)


def _entity_chunk_ids(entity_id: int) -> sa.Select[int]:
    return (
        sa.select(ChunkRow.id)
        .join(SnapshotRow, SnapshotRow.id == ChunkRow.snapshot_id)
        .where(SnapshotRow.entity_id == entity_id)
    )


def referenced_chunk_count(engine: Engine, entity_id: int) -> int:
    """Distinct chunk ids of ``entity_id`` referenced by evidence or assessment retrievals."""
    ids = _entity_chunk_ids(entity_id).scalar_subquery()
    refs = sa.union(
        sa.select(EvidenceRow.chunk_id).where(EvidenceRow.chunk_id.in_(ids)),
        sa.select(AssessmentRetrievalRow.chunk_id).where(AssessmentRetrievalRow.chunk_id.in_(ids)),
    ).subquery()
    with engine.connect() as conn:
        return int(conn.execute(sa.select(sa.func.count()).select_from(refs)).scalar_one())


def _chunk_count(engine: Engine, entity_id: int) -> int:
    ids = _entity_chunk_ids(entity_id).where(*not_hidden(SnapshotRow.id, entity_id))
    stmt = sa.select(sa.func.count()).select_from(ids.subquery())
    with engine.connect() as conn:
        return int(conn.execute(stmt).scalar_one())


def _snapshots(engine: Engine, entity_id: int) -> Iterator[tuple[int, str, str, str]]:
    """Yield ``(id, sha256, content_type, final_url)`` by keyset pages; no bodies held."""
    last = 0
    while True:
        stmt = (
            sa.select(
                SnapshotRow.id, SnapshotRow.sha256, SnapshotRow.content_type, SnapshotRow.final_url
            )
            .where(
                SnapshotRow.entity_id == entity_id,
                SnapshotRow.id > last,
                *not_hidden(SnapshotRow.id, entity_id),
            )
            .order_by(SnapshotRow.id)
            .limit(STREAM_BATCH_SIZE)
        )
        with engine.connect() as conn:
            page = [(int(i), str(d), str(c), str(u)) for i, d, c, u in conn.execute(stmt)]
        if not page:
            return
        yield from page
        last = page[-1][0]


def rechunk_entity(
    engine: Engine,
    entity_id: int,
    *,
    read_raw: ReadRaw,
    chunk: ChunkBody,
    dry_run: bool = False,
) -> RechunkResult:
    """Re-chunk ``entity_id``'s snapshots from raw blobs, then strip boilerplate (docstring)."""
    result = RechunkResult(entity_id=entity_id)
    result.refused = referenced_chunk_count(engine, entity_id)
    if result.refused:
        return result
    result.chunks_before = _chunk_count(engine, entity_id)
    planned = 0
    for snapshot_id, digest, content_type, url in _snapshots(engine, entity_id):
        result.snapshots += 1
        body = read_raw(digest)
        if body is None:
            result.missing.append(snapshot_id)
            planned += _snapshot_chunk_count(engine, snapshot_id)
            continue
        chunks = chunk(body, content_type, url)
        del body
        if chunks is None:
            result.parse_errors.append(snapshot_id)
            planned += _snapshot_chunk_count(engine, snapshot_id)
        elif dry_run:
            planned += sum(1 for _ in chunks)
        else:
            store_chunks(engine, snapshot_id, chunks)
    if dry_run:
        result.chunks_after = planned
        return result
    result.stripped = strip_entity_boilerplate(engine, entity_id)
    result.chunks_after = _chunk_count(engine, entity_id)
    return result


def _snapshot_chunk_count(engine: Engine, snapshot_id: int) -> int:
    stmt = sa.select(sa.func.count(ChunkRow.id)).where(ChunkRow.snapshot_id == snapshot_id)
    with engine.connect() as conn:
        return int(conn.execute(stmt).scalar_one())
