"""Per-entity cross-page boilerplate strip (EQ-02 rank 5, ARCHITECTURE.md §4 Parse & chunk).

After an entity's crawl, chunk rows whose normalised text AND normalised heading path
(casefolded, whitespace collapsed; empty heading elements dropped) repeat on at least
``min_share`` of the entity's pages are deleted, keeping one copy (the lowest
chunk id), so repeated menus and banners stop competing for retrieval slots. Pages counted are
the entity's latest snapshot per URL that has chunks or an HTML media type (so a page emptied by
an earlier pass still counts). A chunk referenced by ``evidence.chunk_id`` or
``assessment_retrieval.chunk_id`` is never deleted. Fewer than ``min_pages`` pages strip nothing.

Memory bound: one entity's page ids plus, per distinct (heading path, chunk text) key, a 32-byte
digest, the first chunk id and the set of page ids it occurs on; chunk texts are streamed in two
passes and never held. Deletes run in batches of :data:`DELETE_BATCH_SIZE` ids.

Production caller: ``_crawl_entity`` in ``app/cli.py``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from typing import Final

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from core.assessment_store import AssessmentRetrievalRow, EvidenceRow
from core.chunk_store import ChunkRow
from core.snapshot_store import SnapshotRow

DEFAULT_MIN_SHARE: Final = 0.5
DEFAULT_MIN_PAGES: Final = 3
DELETE_BATCH_SIZE: Final = 500
STREAM_BATCH_SIZE: Final = 1000
_CHUNKABLE_TYPES: Final = ("text/html", "application/xhtml+xml")  # adapters/html_parser.py


def _norm(text: str) -> str:
    return " ".join(text.split()).casefold()


def _digest(text: str, heading_path: list[str] | None) -> bytes:
    """SHA-256 of JSON ``[normalised path, normalised text]``; the encoding cannot collide."""
    path = [n for n in (_norm(h) for h in heading_path or []) if n]
    return hashlib.sha256(json.dumps([path, _norm(text)]).encode("utf-8")).digest()


def _page_ids(session: Session, entity_id: int) -> list[int]:
    """Latest snapshot id per URL for ``entity_id``, among chunkable snapshots.

    A snapshot counts when it has chunks or an HTML media type (the types ``HtmlParser`` chunks),
    so a page whose chunks were all stripped by an earlier pass still counts.
    """
    has_chunks = sa.exists().where(ChunkRow.snapshot_id == SnapshotRow.id)
    media = sa.func.lower(sa.func.trim(SnapshotRow.content_type))
    is_html = sa.or_(*(media.like(f"{t}%") for t in _CHUNKABLE_TYPES))
    stmt = (
        sa.select(sa.func.max(SnapshotRow.id))
        .where(SnapshotRow.entity_id == entity_id, sa.or_(has_chunks, is_html))
        .group_by(SnapshotRow.url)
    )
    return [int(i) for i in session.scalars(stmt)]


def _stream(session: Session, page_ids: list[int]) -> Iterator[tuple[int, int, bytes]]:
    stmt = (
        sa.select(ChunkRow.id, ChunkRow.snapshot_id, ChunkRow.text, ChunkRow.heading_path)
        .where(ChunkRow.snapshot_id.in_(page_ids))
        .order_by(ChunkRow.id)
        .execution_options(yield_per=STREAM_BATCH_SIZE)
    )
    for chunk_id, snapshot_id, text, heading_path in session.execute(stmt):
        yield chunk_id, snapshot_id, _digest(text, heading_path)


def _delete(session: Session, ids: list[int]) -> int:
    referenced = set(
        session.scalars(sa.select(EvidenceRow.chunk_id).where(EvidenceRow.chunk_id.in_(ids)))
    )
    referenced.update(
        session.scalars(
            sa.select(AssessmentRetrievalRow.chunk_id).where(
                AssessmentRetrievalRow.chunk_id.in_(ids)
            )
        )
    )
    doomed = [i for i in ids if i not in referenced]
    if doomed:
        session.execute(sa.delete(ChunkRow).where(ChunkRow.id.in_(doomed)))
    return len(doomed)


def strip_entity_boilerplate(
    engine: Engine,
    entity_id: int,
    *,
    min_share: float = DEFAULT_MIN_SHARE,
    min_pages: int = DEFAULT_MIN_PAGES,
) -> int:
    """Delete repeated boilerplate chunks of ``entity_id``'s pages; return rows removed."""
    with Session(engine) as session, session.begin():
        page_ids = _page_ids(session, entity_id)
        if len(page_ids) < max(min_pages, 1):
            return 0
        seen: dict[bytes, tuple[int, set[int]]] = {}
        for chunk_id, snapshot_id, digest in _stream(session, page_ids):
            entry = seen.setdefault(digest, (chunk_id, set()))
            entry[1].add(snapshot_id)
        threshold = min_share * len(page_ids)
        keep = {d: first for d, (first, on) in seen.items() if len(on) >= threshold}
        del seen
        if not keep:
            return 0
        doomed = [
            chunk_id
            for chunk_id, _, digest in _stream(session, page_ids)
            if digest in keep and keep[digest] != chunk_id
        ]
        removed = 0
        for start in range(0, len(doomed), DELETE_BATCH_SIZE):
            removed += _delete(session, doomed[start : start + DELETE_BATCH_SIZE])
        return removed
