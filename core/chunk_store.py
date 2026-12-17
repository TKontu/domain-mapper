"""Idempotent ``chunk`` row persistence for the Parse & chunk stage (CH-03).

ARCHITECTURE.md §4 (Parse & chunk) keeps ``snapshot_id``, page, heading path and
character offsets on every chunk; §5 lists the ``chunk`` table columns.
:func:`store_chunks` writes one snapshot's :class:`~core.chunking.Chunk`
iterator to that table so a retry replaces the snapshot's rows instead of
duplicating them. Callers: :func:`core.ingest.ingest_page` (``landscape crawl``) and
:func:`core.rechunk.rechunk_entity` (``landscape rechunk``).

Semantics:

* One transaction per snapshot: delete the snapshot's existing rows, then
  insert the new ones. An error anywhere — including while the input iterator
  is being consumed — rolls the whole snapshot back to its previous rows.
* The same transaction sets the snapshot's ``parsed_chunks`` to the rows written (CR-346), so
  a later boilerplate strip does not change it. Without a snapshot row nothing is set.
* ``chunks`` is consumed lazily in batches of ``batch_size`` records, so at
  most one batch plus the current chunk is held in memory; the input is never
  materialised as a list.
* ``lang`` is the code :func:`~core.language.detect_language` finds in the heading path and text,
  or NULL when they do not decide one (CH-05). Nothing reads it yet.
* ``heading_path`` is stored as a JSON list of strings, matching the ``Chunk`` tuple on read.
* ``batch_size < 1`` raises :class:`ValueError` before the transaction opens,
  so a bad argument cannot delete or write anything.
* The return value is the number of rows written for the snapshot (0 when the
  input is empty, which still clears the snapshot's rows).

The declarative base is ``core.runs.Base`` (reused, not duplicated), so
``core.runs.create_all`` creates the ``chunk`` table alongside the run tables.
Schema migrations remain a separate item (residual below). The nullable
``embedding`` (JSON list of floats) and ``embedding_model`` columns belong to the
Index stage (IX-01, ``core.embed_store``); :func:`store_chunks` writes them NULL,
so it drops a snapshot's embeddings; :func:`core.rechunk.rechunk_keeping_answers` keeps those of
unchanged chunks, and old chunks that a citation needs (:func:`present_chunk`).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Mapped, Session, aliased, mapped_column

from core.chunking import Chunk
from core.language import detect_language
from core.runs import Base
from core.snapshot_store import SnapshotRow

DEFAULT_BATCH_SIZE: Final = 500


class ChunkRow(Base):
    """One persisted chunk; ``(snapshot_id, seq)`` is unique per snapshot."""

    __tablename__ = "chunk"
    __table_args__ = (sa.UniqueConstraint("snapshot_id", "seq", name="uq_chunk_snapshot_seq"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    # Indexed without a foreign key: the snapshot table row lands in a later item.
    snapshot_id: Mapped[int] = mapped_column(index=True)
    seq: Mapped[int] = mapped_column()
    text: Mapped[str] = mapped_column(sa.Text)
    lang: Mapped[str | None] = mapped_column(sa.String(16))
    page: Mapped[int | None] = mapped_column()
    heading_path: Mapped[list[str]] = mapped_column(sa.JSON)
    char_start: Mapped[int] = mapped_column()
    char_end: Mapped[int] = mapped_column()
    embedding: Mapped[list[float] | None] = mapped_column(sa.JSON)
    embedding_model: Mapped[str | None] = mapped_column(sa.String(255))


def present_chunk(row: type[ChunkRow] = ChunkRow) -> sa.ColumnElement[bool]:
    """Whether ``row`` belongs to the last parse of its page, not to an earlier one (REPARSE-722).

    ``landscape rechunk --keep-answers`` keeps an old chunk that a citation still needs after the
    chunks of the new parse, so its ``seq`` is at least the snapshot's ``parsed_chunks``. A parse
    numbers its chunks from 0 and writes that count with them; the boilerplate strip changes
    neither. A snapshot with an unknown count (NULL) was never parsed that way: all are present.
    """
    page = aliased(SnapshotRow)
    old = sa.exists().where(page.id == row.snapshot_id, page.parsed_chunks <= row.seq)
    return ~old.correlate(row)


PRESENT_CHUNK_SQL: Final = (
    "NOT EXISTS (SELECT 1 FROM snapshot p WHERE p.id = c.snapshot_id AND p.parsed_chunks <= c.seq)"
)
""":func:`present_chunk` for readers in plain SQL; the chunk table is ``c`` there."""


def _validate_positive_int(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be an integer >= 1")


def store_chunks(
    engine: Engine,
    snapshot_id: int,
    chunks: Iterable[Chunk],
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> int:
    """Replace ``snapshot_id``'s chunk rows with ``chunks``; return rows written."""
    _validate_positive_int(snapshot_id, "snapshot_id")
    _validate_positive_int(batch_size, "batch_size")

    written = 0
    with Session(engine) as session, session.begin():
        session.execute(sa.delete(ChunkRow).where(ChunkRow.snapshot_id == snapshot_id))
        batch: list[ChunkRow] = []
        for chunk in chunks:
            batch.append(chunk_row(snapshot_id, chunk))
            if len(batch) >= batch_size:
                written += _flush(session, batch)
                batch.clear()
        if batch:
            written += _flush(session, batch)
        session.execute(
            sa.update(SnapshotRow)
            .where(SnapshotRow.id == snapshot_id)
            .values(parsed_chunks=written)
        )
    return written


def chunk_row(snapshot_id: int, chunk: Chunk) -> ChunkRow:
    """The new row of one parsed ``chunk``, without a vector."""
    _validate_positive_int(snapshot_id, "snapshot_id")
    if not isinstance(chunk, Chunk):
        raise ValueError("chunk must be a Chunk")
    return ChunkRow(
        snapshot_id=snapshot_id,
        seq=chunk.seq,
        text=chunk.text,
        lang=detect_language("\n".join((*chunk.heading_path, chunk.text))),
        page=chunk.page,
        heading_path=list(chunk.heading_path),
        char_start=chunk.char_start,
        char_end=chunk.char_end,
        embedding=None,
        embedding_model=None,
    )


def _flush(session: Session, batch: list[ChunkRow]) -> int:
    session.add_all(batch)
    session.flush()
    return len(batch)
