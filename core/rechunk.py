"""Re-chunk stored snapshots from their raw blobs (EQ-06, ARCHITECTURE.md §4 Parse & chunk).

:func:`rechunk_entity` reads each of one entity's ``snapshot`` rows, loads the raw body by its
``sha256`` through ``read_raw`` (the CLI wraps a ``FilesystemBlobStore``, D-005; no fetch),
re-chunks it through ``chunk`` (the CLI wraps the current :func:`~core.parse_chunk.parse_and_chunk`
with the parser of the snapshot's content type) and replaces the snapshot's chunks with
:func:`~core.chunk_store.store_chunks` (one transaction per snapshot). Afterwards
:func:`~core.boilerplate.strip_entity_boilerplate` runs once for the entity, as after a crawl.

Semantics:

* An entity with any chunk referenced by ``evidence.chunk_id`` or ``assessment_retrieval.chunk_id``
  is refused: nothing is read or written and :attr:`RechunkResult.refused` carries the referenced
  count. These are not the only places that hold chunk ids (:mod:`core.boilerplate` lists all): an
  entity cited only by a profile or a presence row is not refused, and those ids are then lost.
* ``read_raw`` returns ``None`` for a missing blob; ``chunk`` returns ``None`` for a body the parser
  rejects. Both are injected so this module imports nothing from ``adapters`` (GV-01 ratchet).
* A snapshot whose blob is missing is listed in :attr:`RechunkResult.missing` and keeps its chunks;
  later snapshots are still processed.
* A body the parser rejects (e.g. a non-HTML type) keeps its
  chunks and is listed in :attr:`RechunkResult.parse_errors`; ingest writes no chunks for such a
  body either.
* ``dry_run`` reports as ``chunks_after`` the chunks the current chunker would produce (plus the
  kept chunks of missing/unparsable snapshots) and writes nothing; no strip runs.

Keeping answers (REPARSE-722): :func:`rechunk_keeping_answers` refuses nothing. Per snapshot:

* **Unchanged chunk:** an old chunk whose text (what is embedded; the heading path is not) is the
  text of a new chunk keeps its row and id, so its vector, citations and retrieval rows stay as
  they are; position, heading path, page and offsets follow the new parse. Among equal texts the
  same heading path goes first, then page order.
* **Citation with a quote** (``evidence``, and the objects in the JSON columns): when its chunk is
  gone, it moves to the new chunk of the same snapshot that holds the quote literally. More than
  one: the first in page order with the heading path of the old chunk, else the first in page
  order. Only the chunk id changes, not the stored label, context or outcome.
* **Reference without a quote** (``assessment_retrieval``, ``market_presence``): moves only to a new
  chunk with exactly the old text. A retrieval row says what the model was shown; a chunk with
  more or less text would make that false.
* **Otherwise** the old chunk is kept behind the chunks of the new parse, where readers of present
  text do not see it (:func:`core.chunk_store.present_chunk`), and the citation is listed. An old
  chunk that nothing refers to any more is deleted.
* The entity is one transaction, with the boilerplate strip in it: a stop leaves all as it was.
  ``dry_run`` is the same transaction rolled back, so its counts are exact (on SQLite it needs the
  write lock). A second run changes nothing.

Not for use beside a running ``assess``, ``understand`` or ``crawl`` of the same entity: a citation
written meanwhile is not seen.

Memory bound of that path: the references of one entity, and the chunk texts of one snapshot twice
(old and new). Of the path above: snapshot metadata is streamed in id order; one raw body and one
parsed document at a time. Production caller of both: ``landscape rechunk``
(:func:`app.cli.run_rechunk`).
"""

from __future__ import annotations

import json
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from core.assessment_store import AssessmentRetrievalRow, EvidenceRow
from core.boilerplate import (
    json_citation_rows,
    json_citations,
    strip_entity_boilerplate,
    strip_in_session,
)
from core.chunk_store import ChunkRow, chunk_row, present_chunk, store_chunks
from core.chunking import Chunk
from core.presence_store import MarketPresenceRow
from core.snapshot_store import SnapshotRow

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
    # Only with :func:`rechunk_keeping_answers`. Citations are all references but retrieval rows;
    # ``unchanged`` and ``vectors_reused`` count chunks left after the strip, ``to_embed`` the
    # present chunks without any vector (of the snapshots not parsed again too).
    unchanged: int = 0
    kept_chunks: int = 0
    citations_in_place: int = 0
    citations_moved: int = 0
    citations_kept: list[str] = field(default_factory=list)
    retrieval_in_place: int = 0
    retrieval_moved: int = 0
    retrieval_kept: int = 0
    vectors_reused: int = 0
    to_embed: int = 0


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
    stmt = sa.select(sa.func.count()).select_from(_entity_chunk_ids(entity_id).subquery())
    with engine.connect() as conn:
        return int(conn.execute(stmt).scalar_one())


def _snapshots(source: Engine | Session, entity_id: int) -> Iterator[tuple[int, str, str, str]]:
    """Yield ``(id, sha256, content_type, final_url)`` by keyset pages; no bodies held."""
    last = 0
    while True:
        stmt = (
            sa.select(
                SnapshotRow.id, SnapshotRow.sha256, SnapshotRow.content_type, SnapshotRow.final_url
            )
            .where(SnapshotRow.entity_id == entity_id, SnapshotRow.id > last)
            .order_by(SnapshotRow.id)
            .limit(STREAM_BATCH_SIZE)
        )
        if isinstance(source, Session):
            found = source.execute(stmt).all()
        else:
            with source.connect() as conn:
                found = conn.execute(stmt).all()
        page = [(int(i), str(d), str(c), str(u)) for i, d, c, u in found]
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


@dataclass
class _Reference:
    """One stored reference to a chunk; ``node`` is the JSON object that holds it, if any."""

    place: str
    chunk_id: int
    quote: str | None
    update: sa.Update | None = None
    node: dict[str, Any] | None = None
    column: str = "chunk_id"

    def move(self, session: Session, chunk_id: int) -> None:
        if self.node is not None:
            self.node["chunk_id"] = chunk_id
        elif self.update is not None:
            session.execute(self.update.values({self.column: chunk_id}))


@dataclass
class _Old:
    """One stored chunk before the new parse, without its vector."""

    id: int
    seq: int
    text: str
    lang: str | None
    page: int | None
    heading_path: list[str]
    char_start: int
    char_end: int


_OLD_COLUMNS: Final = (
    ChunkRow.id,
    ChunkRow.seq,
    ChunkRow.text,
    ChunkRow.lang,
    ChunkRow.page,
    ChunkRow.heading_path,
    ChunkRow.char_start,
    ChunkRow.char_end,
)
_JsonRow = tuple[Any, int, Any, list[_Reference]]


def _load_references(
    session: Session, entity_id: int
) -> tuple[dict[int, list[_Reference]], list[_JsonRow]]:
    """The entity's references by chunk id, and the JSON rows they were read from."""
    ids = _entity_chunk_ids(entity_id).scalar_subquery()
    own = set(session.scalars(_entity_chunk_ids(entity_id)))
    refs: dict[int, list[_Reference]] = defaultdict(list)
    for row_id, chunk_id, quote in session.execute(
        sa.select(EvidenceRow.id, EvidenceRow.chunk_id, EvidenceRow.quote)
        .where(EvidenceRow.chunk_id.in_(ids))
        .order_by(EvidenceRow.id)
    ):
        update = sa.update(EvidenceRow).where(EvidenceRow.id == row_id)
        refs[chunk_id].append(_Reference(f"evidence {row_id}", chunk_id, quote, update))
    retrieval = AssessmentRetrievalRow
    for assessment_id, rank, chunk_id in session.execute(
        sa.select(retrieval.assessment_id, retrieval.rank, retrieval.chunk_id).where(
            retrieval.chunk_id.in_(ids)
        )
    ):
        update = sa.update(retrieval).where(
            retrieval.assessment_id == assessment_id, retrieval.rank == rank
        )
        refs[chunk_id].append(_Reference(_RETRIEVAL, chunk_id, None, update))
    for row_id, held_id in session.execute(
        sa.select(MarketPresenceRow.id, MarketPresenceRow.evidence_id).where(
            MarketPresenceRow.evidence_id.in_(ids)
        )
    ):
        update = sa.update(MarketPresenceRow).where(MarketPresenceRow.id == row_id)
        place = f"market_presence {row_id}"
        refs[held_id or 0].append(
            _Reference(place, held_id or 0, None, update, column="evidence_id")
        )
    json_rows: list[_JsonRow] = []
    for column, row_id, value in json_citation_rows(session, entity_id):
        held: list[_Reference] = []
        for node in json_citations(value):
            if node["chunk_id"] not in own:  # gone before this run, or of another entity
                continue
            text = node.get("quote")
            place = f"{column.class_.__tablename__}.{column.key} {row_id}"
            held.append(
                _Reference(
                    place, node["chunk_id"], text if isinstance(text, str) else None, node=node
                )
            )
            refs[node["chunk_id"]].append(held[-1])
        json_rows.append((column, row_id, value, held))
    return refs, json_rows


_RETRIEVAL: Final = "assessment_retrieval"


def _target(old: _Old, quote: str | None, new: Sequence[tuple[int, Chunk]]) -> int | None:
    """Id of the new chunk a reference to the gone chunk ``old`` moves to; ``None`` keeps ``old``.

    ``new`` is in page order (rule in the module docstring)."""
    if quote is None:
        fits = [(i, c) for i, c in new if c.text == old.text]
    else:
        fits = [(i, c) for i, c in new if quote and quote in c.text]
    same_heading = [i for i, c in fits if list(c.heading_path) == old.heading_path]
    return next(iter(same_heading or [i for i, _ in fits]), None)


def _match(old: Sequence[_Old], new: Sequence[Chunk]) -> dict[int, _Old]:
    """``index in new -> old chunk with that text``, each old chunk once (module docstring)."""
    exact: dict[tuple[str, tuple[str, ...]], deque[_Old]] = defaultdict(deque)
    for row in old:
        exact[row.text, tuple(row.heading_path)].append(row)
    found: dict[int, _Old] = {}
    for i, chunk in enumerate(new):
        if rows := exact.get((chunk.text, tuple(chunk.heading_path))):
            found[i] = rows.popleft()
    used = {row.id for row in found.values()}
    by_text: dict[str, deque[_Old]] = defaultdict(deque)
    for row in old:
        if row.id not in used:
            by_text[row.text].append(row)
    for i, chunk in enumerate(new):
        if i not in found and (rows := by_text.get(chunk.text)):
            found[i] = rows.popleft()
    return found


def _replace_chunks(
    session: Session,
    snapshot_id: int,
    new: Sequence[Chunk],
    refs: dict[int, list[_Reference]],
    result: RechunkResult,
) -> list[int]:
    """Put the new parse of one snapshot in place of the old; return the ids of unchanged chunks."""
    stmt = sa.select(*_OLD_COLUMNS).where(ChunkRow.snapshot_id == snapshot_id)
    old = [_Old(*row) for row in session.execute(stmt.order_by(ChunkRow.seq))]
    same = _match(old, new)
    matched = {row.id for row in same.values()}
    gone = [row for row in old if row.id not in matched]
    # (snapshot_id, seq) is unique at every statement: rows that move step aside first.
    places = {row.id: new[i].seq for i, row in same.items()}
    moving = [r.id for r in old if places.get(r.id) != r.seq]
    if moving:
        session.execute(
            sa.update(ChunkRow)
            .where(ChunkRow.snapshot_id == snapshot_id, ChunkRow.id.in_(moving))
            .values(seq=-1 - ChunkRow.id)
        )
    ids: dict[int, int] = {}
    for i, row in same.items():
        ids[i] = row.id
        fresh = chunk_row(snapshot_id, new[i])
        values = {
            name: getattr(fresh, name)
            for name in ("seq", "lang", "page", "heading_path", "char_start", "char_end")
            if getattr(fresh, name) != getattr(row, name)
        }
        if values:
            session.execute(sa.update(ChunkRow).where(ChunkRow.id == row.id).values(**values))
    # New rows go in before old ones go out, so none gets the id of a chunk of this snapshot.
    added = {i: chunk_row(snapshot_id, c) for i, c in enumerate(new) if i not in same}
    session.add_all(added.values())
    session.flush()
    ids.update((i, row.id) for i, row in added.items())
    session.expunge_all()
    placed = [(ids[i], chunk) for i, chunk in enumerate(new)]
    kept = 0
    doomed: list[int] = []
    for row in gone:
        needed = False
        for ref in refs.get(row.id, ()):
            target = _target(row, ref.quote, placed)
            retrieval = ref.place == _RETRIEVAL
            if target is not None:
                ref.move(session, target)
                result.retrieval_moved += retrieval
                result.citations_moved += not retrieval
                continue
            needed = True
            result.retrieval_kept += retrieval
            if not retrieval:
                result.citations_kept.append(f"{ref.place} chunk {row.id}")
        if needed:
            session.execute(
                sa.update(ChunkRow).where(ChunkRow.id == row.id).values(seq=len(new) + kept)
            )
            kept += 1
        else:
            doomed.append(row.id)
    if doomed:
        session.execute(sa.delete(ChunkRow).where(ChunkRow.id.in_(doomed)))
    session.execute(
        sa.update(SnapshotRow).where(SnapshotRow.id == snapshot_id).values(parsed_chunks=len(new))
    )
    return sorted(matched)


def rechunk_keeping_answers(
    engine: Engine,
    entity_id: int,
    *,
    read_raw: ReadRaw,
    chunk: ChunkBody,
    dry_run: bool = False,
) -> RechunkResult:
    """Re-chunk ``entity_id`` and move its citations along, in one transaction (docstring)."""
    result = RechunkResult(entity_id=entity_id)
    with Session(engine) as session:
        count = sa.select(sa.func.count()).select_from(ChunkRow)
        of_entity = ChunkRow.id.in_(_entity_chunk_ids(entity_id))
        result.chunks_before = session.execute(count.where(of_entity)).scalar_one()
        refs, json_rows = _load_references(session, entity_id)
        unchanged: list[int] = []
        for snapshot_id, digest, content_type, url in _snapshots(session, entity_id):
            result.snapshots += 1
            body = read_raw(digest)
            if body is None:
                result.missing.append(snapshot_id)
                continue
            chunks = chunk(body, content_type, url)
            del body
            if chunks is None:
                result.parse_errors.append(snapshot_id)
                continue
            unchanged += _replace_chunks(session, snapshot_id, list(chunks), refs, result)
        for column, row_id, value, held in json_rows:
            if any(ref.node is not None and ref.node["chunk_id"] != ref.chunk_id for ref in held):
                table = column.class_
                session.execute(
                    sa.update(table)
                    .where(table.id == row_id)
                    .values({column.key: json.dumps(value)})
                )
        result.stripped = strip_in_session(session, entity_id)
        result.chunks_after = session.execute(count.where(of_entity)).scalar_one()
        has_vector = ChunkRow.embedding_model.is_not(None)
        vectors = {
            row_id: bool(held)
            for row_id, held in session.execute(
                sa.select(ChunkRow.id, has_vector).where(of_entity, present_chunk())
            )
        }
        result.kept_chunks = result.chunks_after - len(vectors)
        result.unchanged = sum(row_id in vectors for row_id in unchanged)
        result.vectors_reused = sum(vectors.get(row_id, False) for row_id in unchanged)
        result.to_embed = sum(not held for held in vectors.values())
        every = [ref for held_by in refs.values() for ref in held_by]
        retrieval = sum(ref.place == _RETRIEVAL for ref in every)
        result.retrieval_in_place = retrieval - result.retrieval_moved - result.retrieval_kept
        result.citations_in_place = (
            len(every) - retrieval - result.citations_moved - len(result.citations_kept)
        )
        if dry_run:
            session.rollback()
        else:
            session.commit()
    return result
