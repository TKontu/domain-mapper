"""One immutable ``snapshot`` row per fetch (CR-01).

ARCHITECTURE.md §4 (Crawl & snapshot) stores each fetched body content-addressed
by ``sha256`` and links it to the entity, URL and time; §5 lists the ``snapshot``
table columns. :func:`record_snapshot` writes that metadata row and returns its
id, which :func:`core.chunk_store.store_chunks` takes as ``snapshot_id``.

Semantics:

* One row per call, never updated or deleted by this module. Two calls with
  identical input produce two rows (re-crawls are distinct observations).
* ``parsed_chunks`` (CR-346) is NULL here; :func:`core.chunk_store.store_chunks`
  sets it, the only column written after the insert.
* ``sha256`` is the lowercase hex digest of ``result.body_bytes``; no raw bytes
  are stored here (the raw-storage backend is an open decision).
* ``entity_id`` is nullable and indexed without a foreign key: the entity table
  lands in a later item.
* ``url`` or ``source_kind`` empty raises :class:`ValueError` before a session
  opens, so an invalid call cannot write anything.
* ``run_id`` (CR-15) is the id of the invocation's ``crawl`` run row when the fetch
  was made by ``landscape crawl``; other callers pass ``None``.
* ``fetched_at`` is stored as aware UTC and read back aware UTC on SQLite too
  (see :class:`UtcDateTime`).

The declarative base is ``core.runs.Base`` (reused, not duplicated), so
``core.runs.create_all`` creates the ``snapshot`` table alongside the run and
chunk tables. Schema migrations remain a separate item. The module is
**unwired by design**: the Crawl row's CLI ``crawl`` stage is the production
caller.

Hidden snapshots (SITE-708): inside :func:`hide_snapshots` every reader that selects pages through
:func:`latest_snapshot_ids` or :func:`not_hidden` reads the store as if the given snapshots were
not in it. The commands that send page text to a model or embedding service hide the pages of the
domains their pack excludes (:func:`excluded_snapshots`, SITE-709). Outside it every statement is
as before. The setting belongs to the calling thread; a thread it starts does not have it, so read
the store before.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy import Dialect, Engine
from sqlalchemy.orm import Mapped, Session, aliased, mapped_column
from sqlalchemy.types import TypeDecorator

from adapters.fetcher import FetchResult
from core.runs import Base

# The chunk table by name: core.chunk_store imports this module, so ChunkRow cannot be imported.
_CHUNK = sa.table("chunk", sa.column("snapshot_id", sa.Integer))


class UtcDateTime(TypeDecorator[datetime]):
    """Store an aware datetime as UTC; read it back as aware UTC.

    SQLite has no timezone-aware datetime type, so a plain
    ``DateTime(timezone=True)`` round-trips as naive wall time. Converting on
    bind and re-attaching UTC on read keeps the column's meaning identical on
    SQLite and PostgreSQL.
    """

    impl = sa.DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("fetched_at must be timezone-aware")
        utc = value.astimezone(UTC)
        # SQLite persists wall time only: hand it the UTC wall time without
        # tzinfo so a non-UTC input is not silently stored as local time.
        return utc.replace(tzinfo=None) if dialect.name == "sqlite" else utc

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class SnapshotRow(Base):
    """One fetched observation; append-only except ``parsed_chunks``, no delete path."""

    __tablename__ = "snapshot"
    # Covers the latest_snapshot_ids NOT EXISTS probe (EQ-03): page, then recency.
    # create_all does not add it to tables that already exist.
    __table_args__ = (
        sa.Index("ix_snapshot_page_latest", "entity_id", "final_url", "fetched_at", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # Indexed without a foreign key: the entity table row lands in a later item.
    entity_id: Mapped[int | None] = mapped_column(index=True)
    url: Mapped[str] = mapped_column(sa.Text)
    final_url: Mapped[str] = mapped_column(sa.Text)
    content_type: Mapped[str] = mapped_column(sa.String(255))
    sha256: Mapped[str] = mapped_column(sa.String(64), index=True)
    fetched_at: Mapped[datetime] = mapped_column(UtcDateTime())
    source_kind: Mapped[str] = mapped_column(sa.String(64))
    # The invocation's crawl run row (CR-15); indexed and FK-constrained like
    # ``screen_result.run_id``. NULL for snapshots written outside ``landscape crawl``.
    run_id: Mapped[int | None] = mapped_column(sa.ForeignKey("run.id"), index=True)
    # Chunks the latest parse produced, before any boilerplate strip (CR-346). 0: the fetch did
    # not observe the page's content. NULL: unknown (older row, or a body the parser rejected).
    parsed_chunks: Mapped[int | None] = mapped_column()


def record_snapshot(
    engine: Engine,
    *,
    entity_id: int | None,
    url: str,
    result: FetchResult,
    source_kind: str,
    run_id: int | None = None,
) -> int:
    """Insert one ``snapshot`` row for ``result``; return its id."""
    if not url:
        raise ValueError("url must not be empty")
    if not source_kind:
        raise ValueError("source_kind must not be empty")

    snapshot = SnapshotRow(
        entity_id=entity_id,
        url=url,
        final_url=result.final_url,
        content_type=result.content_type,
        sha256=hashlib.sha256(result.body_bytes).hexdigest(),
        fetched_at=result.fetched_at,
        source_kind=source_kind,
        run_id=run_id,
    )
    with Session(engine) as session, session.begin():
        session.add(snapshot)
        session.flush()
        snapshot_id = snapshot.id
    return snapshot_id


# Hidden snapshot ids by entity id; see the module docstring.
_HIDDEN: ContextVar[Mapping[int | None, frozenset[int]] | None] = ContextVar(
    "hidden_snapshots", default=None
)


def excluded_snapshots(
    engine: Engine, excluded: Callable[[str], bool], entity_id: int | None = None
) -> dict[int | None, frozenset[int]]:
    """Ids by entity of the snapshots whose ``final_url`` or ``url`` is ``excluded`` (SITE-708).

    Streams the addresses of the store, or of ``entity_id``; no page text is read."""
    stmt = sa.select(
        SnapshotRow.id, SnapshotRow.entity_id, SnapshotRow.url, SnapshotRow.final_url
    ).execution_options(yield_per=1000)
    if entity_id is not None:
        stmt = stmt.where(SnapshotRow.entity_id == entity_id)
    found: dict[int | None, set[int]] = {}
    with engine.connect() as conn:
        for snapshot_id, owner, url, final_url in conn.execute(stmt):
            if excluded(final_url) or excluded(url):
                found.setdefault(owner, set()).add(snapshot_id)
    return {owner: frozenset(ids) for owner, ids in found.items()}


@contextmanager
def hide_snapshots(ids: Mapping[int | None, frozenset[int]]) -> Iterator[None]:
    """Read the store without the snapshots ``ids`` (by entity) until the context ends."""
    token = _HIDDEN.set(ids)
    try:
        yield
    finally:
        _HIDDEN.reset(token)


def hidden_snapshots(entity_id: int | None = None) -> frozenset[int]:
    """The snapshots hidden now: those of ``entity_id``, or all without one."""
    hidden = _HIDDEN.get() or {}
    if entity_id is not None:
        return hidden.get(entity_id, frozenset())
    return frozenset().union(*hidden.values())


def not_hidden(column: Any, entity_id: int | None = None) -> tuple[sa.ColumnElement[bool], ...]:
    """``where`` clauses that leave hidden snapshots out of ``column``; none when none is hidden.

    The ids are written into the SQL text, so that they do not count as bound parameters, of which
    a database allows only some ten thousand."""
    ids = sorted(hidden_snapshots(entity_id))
    if not ids:
        return ()
    listed = sa.bindparam(None, ids, sa.Integer, expanding=True, literal_execute=True)
    return (column.not_in(listed),)


def _not_known_empty(row: type[SnapshotRow]) -> sa.ColumnElement[bool]:
    """Whether ``row`` parsed to chunks or its count is unknown; never SQL NULL."""
    return sa.or_(row.parsed_chunks.is_(None), row.parsed_chunks != 0)


def _fetched_by(row: type[SnapshotRow], as_of: datetime | None) -> sa.ColumnElement[bool]:
    """Whether ``row`` was fetched at or before ``as_of``; always true without one."""
    return sa.true() if as_of is None else row.fetched_at <= as_of


def _page_has_text(
    of: type[SnapshotRow], as_of: datetime | None, entity_id: int | None
) -> sa.ColumnElement[bool]:
    """Whether a snapshot of ``of``'s page is not known to be empty and still has a chunk."""
    other = aliased(SnapshotRow)
    return (
        sa.exists()
        .where(
            other.final_url == of.final_url,
            other.entity_id.is_not_distinct_from(of.entity_id),
            _not_known_empty(other),
            _fetched_by(other, as_of),
            *not_hidden(other.id, entity_id),
            sa.exists().where(_CHUNK.c.snapshot_id == other.id).correlate(other),
        )
        .correlate(of)
    )


def latest_snapshot_ids(
    entity_id: int | None = None, *, as_of: datetime | None = None
) -> sa.Select[int]:
    """Select the id of the current snapshot per page (EQ-03 rank 2, CR-346).

    A page is ``(entity_id, final_url)``, NULL entity_id its own group; current is the
    greatest ``fetched_at``, ties broken by the greatest id. A snapshot that parsed to no
    chunks (``parsed_chunks`` 0) is passed over when another snapshot of the page has text. One
    whose chunks the boilerplate strip deleted is not, and NULL (unknown) is not. With
    ``entity_id`` given, only that entity's snapshots are selected. With ``as_of`` (SD-04)
    snapshots fetched later are ignored: what was current at that time. Snapshots hidden by
    :func:`hide_snapshots` are ignored as if they were not stored. One portable SQL
    statement (NOT EXISTS), one id per page.
    """
    newer = aliased(SnapshotRow)
    beaten = sa.exists().where(
        newer.final_url == SnapshotRow.final_url,
        newer.entity_id.is_not_distinct_from(SnapshotRow.entity_id),
        sa.or_(
            newer.fetched_at > SnapshotRow.fetched_at,
            sa.and_(newer.fetched_at == SnapshotRow.fetched_at, newer.id > SnapshotRow.id),
        ),
        sa.or_(_not_known_empty(newer), ~_page_has_text(newer, as_of, entity_id)),
        _fetched_by(newer, as_of),
        *not_hidden(newer.id, entity_id),
    )
    stmt = sa.select(SnapshotRow.id).where(
        ~beaten,
        sa.or_(_not_known_empty(SnapshotRow), ~_page_has_text(SnapshotRow, as_of, entity_id)),
        _fetched_by(SnapshotRow, as_of),
        *not_hidden(SnapshotRow.id, entity_id),
    )
    if entity_id is not None:
        stmt = stmt.where(SnapshotRow.entity_id == entity_id)
    return stmt
