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
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy import Dialect, Engine
from sqlalchemy.orm import Mapped, Session, aliased, mapped_column
from sqlalchemy.types import TypeDecorator

from adapters.fetcher import FetchResult
from core.runs import Base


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


def _validate_optional_positive_int(value: int | None, name: str) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be an integer >= 1 or None")


def _validate_non_blank_line(value: str, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-blank string")
    if "\r" in value or "\n" in value:
        raise ValueError(f"{name} must not contain CR or LF characters")


def _validate_optional_aware_datetime(value: datetime | None, name: str) -> None:
    if value is None:
        return
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime or None")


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
    _validate_optional_positive_int(entity_id, "entity_id")
    _validate_optional_positive_int(run_id, "run_id")
    _validate_non_blank_line(url, "url")
    _validate_non_blank_line(source_kind, "source_kind")
    if not isinstance(result, FetchResult):
        raise ValueError("result must be a FetchResult")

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


def _not_known_empty(row: type[SnapshotRow]) -> sa.ColumnElement[bool]:
    """Whether ``row`` parsed to chunks or its count is unknown; never SQL NULL."""
    return sa.or_(row.parsed_chunks.is_(None), row.parsed_chunks != 0)


def _fetched_by(row: type[SnapshotRow], as_of: datetime | None) -> sa.ColumnElement[bool]:
    """Whether ``row`` was fetched at or before ``as_of``; always true without one."""
    return sa.true() if as_of is None else row.fetched_at <= as_of


def _page_has_text(of: type[SnapshotRow], as_of: datetime | None) -> sa.ColumnElement[bool]:
    """Whether a snapshot of ``of``'s page still has a chunk of its last parse.

    A chunk that a later parse only kept for a citation is no text: readers do not see it.
    """
    from core.chunk_store import ChunkRow, present_chunk  # local: chunk_store imports this module

    other = aliased(SnapshotRow)
    return (
        sa.exists()
        .where(
            other.final_url == of.final_url,
            other.entity_id.is_not_distinct_from(of.entity_id),
            _not_known_empty(other),
            _fetched_by(other, as_of),
            sa.exists().where(ChunkRow.snapshot_id == other.id, present_chunk()).correlate(other),
        )
        .correlate(of)
    )


def latest_snapshot_ids(
    entity_id: int | None = None, *, as_of: datetime | None = None
) -> sa.Select[int]:
    """Select the id of the current snapshot per page (EQ-03 rank 2, CR-346).

    A page is ``(entity_id, final_url)``, NULL entity_id its own group; current is the
    greatest ``fetched_at``, ties broken by the greatest id. A snapshot that parsed to no
    chunks (``parsed_chunks`` 0) is passed over when another snapshot of the page has text: a
    chunk that readers see (:func:`core.chunk_store.present_chunk`, REPARSE-723). One whose
    chunks the boilerplate strip deleted is not, and NULL (unknown) is not. With ``entity_id``
    given, only that entity's snapshots are selected. With ``as_of`` (SD-04) snapshots fetched
    later are ignored: what was current at that time. One portable SQL statement (NOT EXISTS),
    one id per page.
    """
    _validate_optional_positive_int(entity_id, "entity_id")
    _validate_optional_aware_datetime(as_of, "as_of")
    newer = aliased(SnapshotRow)
    beaten = sa.exists().where(
        newer.final_url == SnapshotRow.final_url,
        newer.entity_id.is_not_distinct_from(SnapshotRow.entity_id),
        sa.or_(
            newer.fetched_at > SnapshotRow.fetched_at,
            sa.and_(newer.fetched_at == SnapshotRow.fetched_at, newer.id > SnapshotRow.id),
        ),
        sa.or_(_not_known_empty(newer), ~_page_has_text(newer, as_of)),
        _fetched_by(newer, as_of),
    )
    stmt = sa.select(SnapshotRow.id).where(
        ~beaten,
        sa.or_(_not_known_empty(SnapshotRow), ~_page_has_text(SnapshotRow, as_of)),
        _fetched_by(SnapshotRow, as_of),
    )
    if entity_id is not None:
        stmt = stmt.where(SnapshotRow.entity_id == entity_id)
    return stmt
