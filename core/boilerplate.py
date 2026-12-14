"""Per-entity cross-page boilerplate strip (EQ-02 rank 5, ARCHITECTURE.md §4 Parse & chunk).

After an entity's crawl, chunk rows whose normalised text AND normalised heading path
(casefolded, whitespace collapsed; empty heading elements dropped) repeat on at least
``min_share`` of the entity's pages are deleted, keeping one copy (the lowest
chunk id), so repeated menus and banners stop competing for retrieval slots. For a chunk of at
least :data:`LONG_TEXT_WORDS` words the heading path is not looked at: a menu or cookie notice
stands under the title of each page, and is the same text all the same (TEXT-721). Pages counted are
the entity's latest snapshot per URL that has chunks or an HTML media type (so a page emptied by
an earlier pass still counts). PDF documents are not pages here (SO-01): they carry no site menu,
so counting them would lower the share of one that is on every page. A chunk that something stored
refers to (:func:`cited_chunk_ids`) is never deleted, and an old chunk kept by ``rechunk
--keep-answers`` is not read here at all: it must not be the one copy that stays. Fewer than
``min_pages`` pages strip nothing.

Places that hold chunk ids (REPARSE-722): ``evidence.chunk_id``, ``assessment_retrieval.chunk_id``,
``market_presence.evidence_id``, and inside JSON text ``entity_brief.roles_json``,
``offering.markers_json`` and ``offering.verifier_json``. None is a foreign key.
``page_note.notes_json`` holds places on its page, not ids.

Section-level fingerprints (EQ-04; ported from the operator's TKontu/raappa
``src/services/extraction/domain_dedup.py``): pages are also grouped by URL path prefix (the first
``path_depth`` path segments of the snapshot URL, ``/`` for the root). In a group of at least
``min_pages`` pages, a key not already stripped entity-wide that repeats on at least
``max(section_floor, min_share * group size)`` of the group's pages is deleted from that group,
keeping the group's lowest chunk id. Keys unique to a page, or repeated only in other groups, stay.

Memory bound: one entity's page ids and URL prefixes plus, per distinct (path prefix, heading path,
chunk text) key, a 32-byte digest and three integers (lowest chunk id, last page id seen,
distinct page count). The first pass streams chunks ordered by (page id, chunk id), so a key's
chunks on one page arrive together and a page is counted once without holding a set; chunk
texts are streamed in two passes and never held. Deletes flush in batches of
:data:`DELETE_BATCH_SIZE` ids while the second pass streams; no list of all doomed ids is held.

Production callers: ``_crawl_entity`` in ``app/cli.py`` and :mod:`core.rechunk`.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator
from typing import Any, Final
from urllib.parse import urlsplit

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from core.assessment_store import AssessmentRetrievalRow, EvidenceRow
from core.brief_store import EntityBriefRow, OfferingRow
from core.chunk_store import ChunkRow, present_chunk
from core.entity_store import Entity
from core.presence_store import MarketPresenceRow
from core.snapshot_store import SnapshotRow

DEFAULT_MIN_SHARE: Final = 0.5
DEFAULT_MIN_PAGES: Final = 3
DEFAULT_SECTION_FLOOR: Final = 3
DEFAULT_PATH_DEPTH: Final = 1
LONG_TEXT_WORDS: Final = 20
DELETE_BATCH_SIZE: Final = 500
STREAM_BATCH_SIZE: Final = 1000
_CHUNKABLE_TYPES: Final = ("text/html", "application/xhtml+xml")  # adapters/html_parser.py
JSON_CITATIONS: Final[tuple[sa.orm.InstrumentedAttribute[str], ...]] = (
    EntityBriefRow.roles_json,
    OfferingRow.markers_json,
    OfferingRow.verifier_json,
)
"""Text columns with a JSON value that cites chunks: objects with ``chunk_id`` and ``quote``."""


def merged_entity_ids(session: Session, entity_id: int) -> list[int]:
    """``entity_id`` and every entity merged into it: a merge moves pages, not old profiles."""
    ids = [entity_id]
    for found in ids:  # grows while it is read: a source can have sources of its own
        stmt = sa.select(Entity.id).where(Entity.merged_into == found).order_by(Entity.id)
        ids += [i for i in session.scalars(stmt) if i not in ids]
    return ids


def json_citations(value: object) -> Iterator[dict[str, Any]]:
    """Every object in the JSON ``value`` that has an integer ``chunk_id``."""
    if isinstance(value, dict):
        if isinstance(value.get("chunk_id"), int):
            yield value
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            yield from json_citations(item)


def json_citation_rows(
    session: Session, entity_id: int
) -> Iterator[tuple[sa.orm.InstrumentedAttribute[str], int, Any]]:
    """``(column, row id, parsed value)`` of each :data:`JSON_CITATIONS` text of the entity.

    Text that is not JSON cites nothing, as for its readers."""
    owners = merged_entity_ids(session, entity_id)
    for column in JSON_CITATIONS:
        table = column.class_
        stmt = sa.select(table.id, column).where(table.entity_id.in_(owners)).order_by(table.id)
        for row_id, raw in session.execute(stmt).all():
            try:
                yield column, row_id, json.loads(raw)
            except ValueError:
                continue


def cited_chunk_ids(
    session: Session, entity_id: int, ids: Iterable[int] | sa.Select[int]
) -> set[int]:
    """Those of the entity's chunk ``ids`` that something stored refers to (module docstring).

    ``ids`` may be a query, for more ids than one statement takes as parameters.
    """
    wanted = set(session.scalars(ids) if isinstance(ids, sa.Select) else ids)
    within = ids if isinstance(ids, sa.Select) else wanted
    found: set[int] = set()
    for column in (
        EvidenceRow.chunk_id,
        AssessmentRetrievalRow.chunk_id,
        MarketPresenceRow.evidence_id,
    ):
        found.update(i for i in session.scalars(sa.select(column).where(column.in_(within))) if i)
    for _, _, value in json_citation_rows(session, entity_id):
        found.update(c["chunk_id"] for c in json_citations(value) if c["chunk_id"] in wanted)
    return found


def _norm(text: str) -> str:
    return " ".join(text.split()).casefold()


def _digest(text: str, heading_path: list[str] | None) -> bytes:
    """SHA-256 of JSON ``[normalised path, normalised text]``; the encoding cannot collide.

    The path of a text of :data:`LONG_TEXT_WORDS` words or more is not looked at.
    """
    long = len(text.split()) >= LONG_TEXT_WORDS
    path = None if long else [n for n in (_norm(h) for h in heading_path or []) if n]
    return hashlib.sha256(json.dumps([path, _norm(text)]).encode("utf-8")).digest()


def path_prefix(url: str, depth: int = DEFAULT_PATH_DEPTH) -> str:
    """First ``depth`` path segments of ``url`` as ``/a/b``; ``/`` for a root or unparsable URL."""
    try:
        path = urlsplit(url).path
    except ValueError:
        return "/"
    segments = [s for s in path.split("/") if s][:depth]
    return "/" + "/".join(segments)


def _page_ids(session: Session, entity_id: int) -> dict[int, str]:
    """Latest snapshot id per URL for ``entity_id`` (mapped to that URL), among chunkable ones.

    A snapshot counts when it has chunks or an HTML media type (the types ``HtmlParser`` chunks),
    so a page whose chunks were all stripped by an earlier pass still counts.
    """
    has_chunks = sa.exists().where(ChunkRow.snapshot_id == SnapshotRow.id)
    media = sa.func.lower(sa.func.trim(SnapshotRow.content_type))
    is_html = sa.or_(*(media.like(f"{t}%") for t in _CHUNKABLE_TYPES))
    stmt = (
        sa.select(sa.func.max(SnapshotRow.id), SnapshotRow.url)
        .where(
            SnapshotRow.entity_id == entity_id,
            sa.or_(has_chunks, is_html),
            ~media.like("application/pdf%"),
        )
        .group_by(SnapshotRow.url)
    )
    return {int(i): url for i, url in session.execute(stmt)}


def _stream(session: Session, page_ids: list[int]) -> Iterator[tuple[int, int, bytes]]:
    stmt = (
        sa.select(ChunkRow.id, ChunkRow.snapshot_id, ChunkRow.text, ChunkRow.heading_path)
        .where(ChunkRow.snapshot_id.in_(page_ids), present_chunk())
        .order_by(ChunkRow.snapshot_id, ChunkRow.id)
        .execution_options(yield_per=STREAM_BATCH_SIZE)
    )
    for chunk_id, snapshot_id, text, heading_path in session.execute(stmt):
        yield chunk_id, snapshot_id, _digest(text, heading_path)


def _delete(session: Session, entity_id: int, ids: list[int]) -> int:
    referenced = cited_chunk_ids(session, entity_id, ids)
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
    section_floor: int = DEFAULT_SECTION_FLOOR,
    path_depth: int = DEFAULT_PATH_DEPTH,
) -> int:
    """Delete repeated boilerplate chunks of ``entity_id``'s pages; return rows removed.

    Entity-wide repeats go first; then per URL path-prefix group (module docstring).
    """
    with Session(engine) as session, session.begin():
        return strip_in_session(
            session,
            entity_id,
            min_share=min_share,
            min_pages=min_pages,
            section_floor=section_floor,
            path_depth=path_depth,
        )


def strip_in_session(
    session: Session,
    entity_id: int,
    *,
    min_share: float = DEFAULT_MIN_SHARE,
    min_pages: int = DEFAULT_MIN_PAGES,
    section_floor: int = DEFAULT_SECTION_FLOOR,
    path_depth: int = DEFAULT_PATH_DEPTH,
) -> int:
    """:func:`strip_entity_boilerplate` inside the caller's transaction."""
    pages = _page_ids(session, entity_id)
    if len(pages) < max(min_pages, 1):
        return 0
    page_ids = list(pages)
    prefix_of = {pid: path_prefix(url, path_depth) for pid, url in pages.items()}
    del pages
    group_size: dict[str, int] = {}
    for prefix in prefix_of.values():
        group_size[prefix] = group_size.get(prefix, 0) + 1
    # Per key: (lowest chunk id, last page id seen, distinct page count). _stream groups
    # chunks by page, so a page differing from the last one seen is a new page for the key.
    seen: dict[tuple[bytes, str], tuple[int, int, int]] = {}
    for chunk_id, snapshot_id, digest in _stream(session, page_ids):
        key = (digest, prefix_of[snapshot_id])
        prev = seen.get(key)
        if prev is None:
            seen[key] = (chunk_id, snapshot_id, 1)
        else:
            low, last, count = prev
            seen[key] = (
                min(low, chunk_id),
                snapshot_id,
                count + (snapshot_id != last),
            )
    # Entity-wide: groups are disjoint, so page counts add up across prefixes.
    totals: dict[bytes, tuple[int, int]] = {}
    for (digest, _), (first, _last, on) in seen.items():
        low, count = totals.get(digest, (first, 0))
        totals[digest] = (min(low, first), count + on)
    threshold = min_share * len(page_ids)
    keep = {d: first for d, (first, count) in totals.items() if count >= threshold}
    del totals
    section_keep = {
        key: first
        for key, (first, _last, on) in seen.items()
        if key[0] not in keep
        and group_size[key[1]] >= max(min_pages, 1)
        and on >= max(section_floor, min_share * group_size[key[1]])
    }
    del seen
    if not keep and not section_keep:
        return 0
    # Deletes flush while the stream is open: only already-streamed ids are deleted, and an
    # owner (lowest chunk id per key) is never deleted, so later rows' fate is unchanged.
    removed = 0
    batch: list[int] = []
    for chunk_id, snapshot_id, digest in _stream(session, page_ids):
        owner = keep.get(digest)
        if owner is None:
            owner = section_keep.get((digest, prefix_of[snapshot_id]))
        if owner is not None and owner != chunk_id:
            batch.append(chunk_id)
            if len(batch) >= DELETE_BATCH_SIZE:
                removed += _delete(session, entity_id, batch)
                batch = []
    if batch:
        removed += _delete(session, entity_id, batch)
    return removed
