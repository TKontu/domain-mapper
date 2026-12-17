"""``screen_result`` rows and bounded entity text for the Screen stage (SC-02).

ARCHITECTURE.md §4 stage 3 (Screen & classify) and §5: one ``screen_result`` row records the
small local model's verdict for one entity — in scope, its scope segments, confidence, reason and
whether it needs review. :func:`record_screen_result` also moves the entity's status
(``in_scope``/``out_of_scope``/``borderline``/``insufficient_text``) in the same transaction, so a
result and its status never disagree.

:func:`load_entity_text` samples the entity's current pages within ``max_chars`` (SC-03), reading
a few chunks of a page at a time, so one entity's whole chunk set is never held in memory.
:func:`is_screen_owed` and :func:`reopen_owed_unit` decide from the stored ``screen`` work units
whether that text still needs a verdict.

The declarative base is ``core.runs.Base`` (reused, not duplicated), so
``core.runs.create_all`` creates the ``screen_result`` table alongside the run, entity, snapshot
and chunk tables. Schema migrations remain a separate item. Consumption by the review queue and
the Assess stage is a later row (unwired here); the production writer is ``landscape screen``.
:func:`latest_screen_segments` is read by ``app.cli.run_scores`` (``landscape scores``, AG-02).
"""

from __future__ import annotations

import hashlib
import re
from collections import deque
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

import sqlalchemy as sa
from sqlalchemy import Dialect, Engine
from sqlalchemy.orm import Mapped, Session, mapped_column
from sqlalchemy.types import TypeDecorator

from core.chunk_store import ChunkRow, present_chunk
from core.entity_store import STATUS_UNSCREENED, Entity, not_merged_entity
from core.links import is_deferred_link
from core.page_boilerplate import is_code_text, is_page_boilerplate
from core.runs import DONE, FINISHED, PENDING, Base, Run, WorkUnit
from core.screen import ScreenResult
from core.site_notice import is_site_notice
from core.snapshot_store import SnapshotRow, latest_snapshot_ids

DEFAULT_MAX_CHARS: Final = 8000
"""Characters of entity text handed to ``screen_entity`` (matches its SC-01 default)."""

STATUS_IN_SCOPE: Final = "in_scope"
STATUS_OUT_OF_SCOPE: Final = "out_of_scope"
STATUS_BORDERLINE: Final = "borderline"
STATUS_INSUFFICIENT_TEXT: Final = "insufficient_text"
"""The stored text is too thin to decide (SC-06); not a "no"."""

SCREENED_STATUSES: Final = frozenset(
    {STATUS_IN_SCOPE, STATUS_OUT_OF_SCOPE, STATUS_BORDERLINE, STATUS_INSUFFICIENT_TEXT}
)
_VALID_REVIEW_STATUSES: Final = frozenset({*SCREENED_STATUSES, STATUS_UNSCREENED})

PAGE_TURN_CHARS: Final = 500
"""Characters one page adds per round-robin turn: at the default bound, 16 long pages fit."""

_STAGE: Final = "screen"
_TEXT_SEPARATOR: Final = "\n\n"
_CHUNK_BATCH: Final = 8
_BLANK_LINE: Final = re.compile(r"\n\s*\n")


def _utcnow() -> datetime:
    return datetime.now(UTC)


class UtcDateTime(TypeDecorator[datetime]):
    """Store an aware datetime as UTC; read it back as aware UTC.

    Same contract as :class:`core.snapshot_store.UtcDateTime`; SQLite persists wall time only, so
    the value is converted to UTC wall time on bind and re-tagged UTC on read.
    """

    impl = sa.DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("created_at must be timezone-aware")
        utc = value.astimezone(UTC)
        return utc.replace(tzinfo=None) if dialect.name == "sqlite" else utc

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class ScreenResultRow(Base):
    """One model screening verdict for one entity; append-only, one row per screening."""

    __tablename__ = "screen_result"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Indexed without a foreign key, like snapshot.entity_id: the row outlives entity deletes.
    entity_id: Mapped[int] = mapped_column(index=True)
    run_id: Mapped[int] = mapped_column(sa.ForeignKey("run.id"), index=True)
    in_scope: Mapped[bool] = mapped_column()
    segments: Mapped[list[str]] = mapped_column(sa.JSON)
    confidence: Mapped[float] = mapped_column()
    reason: Mapped[str] = mapped_column(sa.Text)
    borderline: Mapped[bool] = mapped_column()
    # SC-06: NULL on rows older than the column, whose prompt did not ask.
    enough_text: Mapped[bool | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=_utcnow)


def status_for_result(result: ScreenResult) -> str:
    """Map a screening verdict to the entity status stored in ``entity.status``."""
    if not result.enough_text:
        return STATUS_INSUFFICIENT_TEXT
    if result.borderline:
        return STATUS_BORDERLINE
    return STATUS_IN_SCOPE if result.in_scope else STATUS_OUT_OF_SCOPE


def record_screen_result(
    engine: Engine,
    *,
    entity_id: int,
    run_id: int,
    result: ScreenResult,
) -> str:
    """Write ``result`` and set the entity's status in one transaction; return the status.

    Raises :class:`ValueError` without writing anything when ``entity_id`` does not exist, so a
    result row can never be stored without the matching status change.
    """
    status = status_for_result(result)
    with Session(engine) as session, session.begin():
        entity = session.get(Entity, entity_id)
        if entity is None:
            raise ValueError(f"entity {entity_id} not found")
        entity.status = status
        session.add(
            ScreenResultRow(
                entity_id=entity_id,
                run_id=run_id,
                in_scope=result.in_scope,
                segments=list(result.segments),
                confidence=result.confidence,
                reason=result.reason,
                borderline=result.borderline,
                enough_text=result.enough_text,
            )
        )
    return status


@dataclass(frozen=True, slots=True)
class ScreenOverride:
    """Result of one manual screening status override via :func:`set_screen_status`."""

    entity_id: int
    primary_domain: str
    name: str
    previous_status: str
    status: str
    segments: tuple[str, ...]
    reason: str
    run_id: int
    screen_result_id: int


def _validate_single_line_str(name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip() or "\r" in value or "\n" in value:
        raise ValueError(f"{name} must be a single-line non-blank string, got {value!r}")
    return value.strip()


def set_screen_status(
    engine: Engine,
    *,
    scope_id: str,
    entity_id: int,
    status: str,
    reason: str,
    segments: Sequence[str] | None = None,
) -> ScreenOverride:
    """Manually override an entity's screening status with an auditable verdict (TRIAGE-772).

    Validates all arguments before opening a database session. Updates ``entity.status`` and
    inserts a finished ``screen_set`` :class:`~core.runs.Run` and a matching
    :class:`ScreenResultRow` in one transaction. When ``segments`` is ``None``, preserves the
    entity's latest stored segments (or ``()`` if none exist). Raises :class:`ValueError` without
    writing any rows if the entity is missing, belongs to another scope, or is merged.

    Production caller: ``app.cli.run_screen_set`` (``landscape screen-set``).
    """
    _validate_single_line_str("scope_id", scope_id)
    if isinstance(entity_id, bool) or not isinstance(entity_id, int) or entity_id < 1:
        raise ValueError(f"entity_id must be a positive int, got {entity_id!r}")
    if not isinstance(status, str) or status not in SCREENED_STATUSES:
        valid = ", ".join(sorted(SCREENED_STATUSES))
        raise ValueError(f"status must be one of {valid}, got {status!r}")
    clean_reason = _validate_single_line_str("reason", reason)

    explicit_segments: tuple[str, ...] | None = None
    if segments is not None:
        if isinstance(segments, (str, bytes, bytearray)) or not isinstance(segments, Sequence):
            raise ValueError(
                f"segments must be a sequence of strings, got {type(segments).__name__}"
            )
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in segments:
            stripped = _validate_single_line_str("segment", item)
            if stripped not in seen:
                seen.add(stripped)
                cleaned.append(stripped)
        explicit_segments = tuple(cleaned)

    with Session(engine) as session, session.begin():
        entity = session.get(Entity, entity_id)
        if entity is None:
            raise ValueError(f"entity {entity_id} not found")
        if entity.scope_id != scope_id:
            raise ValueError(
                f"entity {entity_id} belongs to scope {entity.scope_id!r}, not {scope_id!r}"
            )
        if entity.merged_into is not None:
            raise ValueError(
                f"entity {entity_id} is merged into entity {entity.merged_into}"
                " and cannot be overridden"
            )
        previous_status = entity.status
        primary_domain = entity.primary_domain
        name = entity.name
        if explicit_segments is not None:
            resolved_segments = explicit_segments
        else:
            latest = _latest_screen_rows(session, [entity_id]).get(entity_id)
            resolved_segments = () if latest is None else tuple(latest.segments)

        now = _utcnow()
        run = Run(stage="screen_set", status=FINISHED, started_at=now, finished_at=now)
        session.add(run)
        session.flush()
        row = ScreenResultRow(
            entity_id=entity_id,
            run_id=run.id,
            in_scope=(status == STATUS_IN_SCOPE),
            segments=list(resolved_segments),
            confidence=1.0,
            reason=clean_reason,
            borderline=(status == STATUS_BORDERLINE),
            enough_text=(status != STATUS_INSUFFICIENT_TEXT),
            created_at=now,
        )
        session.add(row)
        session.flush()
        entity.status = status
        run_id = run.id
        screen_result_id = row.id

    return ScreenOverride(
        entity_id=entity_id,
        primary_domain=primary_domain,
        name=name,
        previous_status=previous_status,
        status=status,
        segments=resolved_segments,
        reason=clean_reason,
        run_id=run_id,
        screen_result_id=screen_result_id,
    )


def latest_screen_segments(engine: Engine, entity_id: int) -> tuple[str, ...] | None:
    """Return the segments of ``entity_id``'s latest screen result; read-only.

    Latest is the highest ``created_at``, ties broken by the highest ``id``. ``None`` when the
    entity has no screen result. Production caller: ``app.cli.run_scores``.
    """
    stmt = (
        sa.select(ScreenResultRow.segments)
        .where(ScreenResultRow.entity_id == entity_id)
        .order_by(ScreenResultRow.created_at.desc(), ScreenResultRow.id.desc())
        .limit(1)
    )
    with Session(engine) as session:
        segments = session.execute(stmt).scalar_one_or_none()
    return None if segments is None else tuple(segments)


def latest_screen_segments_many(
    engine: Engine, entity_ids: Sequence[int]
) -> dict[int, tuple[str, ...]]:
    """Return each of ``entity_ids``' latest screen segments; read-only (AG-05).

    One query for all ids (callers bound the ``IN`` list; ``run_scores_export`` uses <=500).
    Latest is the highest ``created_at``, ties broken by the highest ``id`` — the same rule as
    :func:`latest_screen_segments`. Entities without a screen result are absent; empty input
    returns ``{}`` without querying. Production caller: ``app.cli.run_scores_export``.
    """
    if not entity_ids:
        return {}
    rank = (
        sa.func.row_number()
        .over(
            partition_by=ScreenResultRow.entity_id,
            order_by=(ScreenResultRow.created_at.desc(), ScreenResultRow.id.desc()),
        )
        .label("rank")
    )
    inner = sa.select(ScreenResultRow.id, rank).where(
        ScreenResultRow.entity_id.in_(list(entity_ids))
    )
    ranked = inner.subquery()
    table = ScreenResultRow.__table__
    stmt = (
        sa.select(table.c.entity_id, table.c.segments)
        .join(ranked, ranked.c.id == table.c.id)
        .where(ranked.c.rank == 1)
        .order_by(table.c.entity_id)
    )
    with Session(engine) as session:
        return {entity_id: tuple(segments) for entity_id, segments in session.execute(stmt)}


@dataclass(frozen=True, slots=True)
class ScreenReview:
    """One entity paired with its latest screening verdict, read by :func:`iter_screen_reviews`."""

    entity_id: int
    primary_domain: str
    name: str
    status: str
    in_scope: bool | None
    segments: tuple[str, ...]
    confidence: float | None
    reason: str | None
    borderline: bool | None
    enough_text: bool | None
    screened_at: datetime | None


def iter_screen_reviews(
    engine: Engine,
    scope_id: str,
    *,
    status: str | None = STATUS_BORDERLINE,
    limit: int | None = None,
    batch: int = 500,
) -> Iterator[ScreenReview]:
    """Stream unmerged entities of ``scope_id`` with their latest screening verdict (TRIAGE-771).

    Entities are keyset-paged by ascending ``Entity.id`` in batches of at most ``batch``; each
    page fetches the latest ``ScreenResultRow`` (highest ``created_at``, ties broken by highest
    ``id``) in one bounded query, so memory is bounded by ``batch``. Entities without a
    ``screen_result`` row still yield with verdict fields set to ``None`` and ``segments=()``.

    Production caller: ``app.cli.run_screen_list`` (``landscape screen-list``).
    """
    if not isinstance(scope_id, str) or not scope_id.strip():
        raise ValueError(f"scope_id must be a non-blank string, got {scope_id!r}")
    if isinstance(batch, bool) or not isinstance(batch, int) or batch < 1:
        raise ValueError(f"batch must be a positive int, got {batch!r}")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 1):
        raise ValueError(f"limit must be a positive int, got {limit!r}")
    if status is not None and (not isinstance(status, str) or status not in _VALID_REVIEW_STATUSES):
        valid = ", ".join(sorted(_VALID_REVIEW_STATUSES))
        raise ValueError(f"status must be one of {valid}, got {status!r}")
    return _iter_screen_reviews(engine, scope_id, status=status, limit=limit, batch=batch)


def _iter_screen_reviews(
    engine: Engine,
    scope_id: str,
    *,
    status: str | None,
    limit: int | None,
    batch: int,
) -> Iterator[ScreenReview]:
    last_id = 0
    remaining = limit
    while remaining is None or remaining > 0:
        page_size = batch if remaining is None else min(batch, remaining)
        entity_stmt = (
            sa.select(Entity.id, Entity.primary_domain, Entity.name, Entity.status)
            .where(Entity.scope_id == scope_id, Entity.id > last_id, not_merged_entity())
            .order_by(Entity.id)
            .limit(page_size)
        )
        if status is not None:
            entity_stmt = entity_stmt.where(Entity.status == status)
        with Session(engine) as session:
            entity_rows = list(session.execute(entity_stmt))
            if not entity_rows:
                return
            entity_ids = [row[0] for row in entity_rows]
            latest_by_entity = _latest_screen_rows(session, entity_ids)
            page: list[ScreenReview] = []
            for entity_id, primary_domain, name, stored_status in entity_rows:
                verdict = latest_by_entity.get(entity_id)
                if verdict is None:
                    page.append(
                        ScreenReview(
                            entity_id=entity_id,
                            primary_domain=primary_domain,
                            name=name,
                            status=stored_status,
                            in_scope=None,
                            segments=(),
                            confidence=None,
                            reason=None,
                            borderline=None,
                            enough_text=None,
                            screened_at=None,
                        )
                    )
                else:
                    page.append(
                        ScreenReview(
                            entity_id=entity_id,
                            primary_domain=primary_domain,
                            name=name,
                            status=stored_status,
                            in_scope=verdict.in_scope,
                            segments=tuple(verdict.segments),
                            confidence=verdict.confidence,
                            reason=verdict.reason,
                            borderline=verdict.borderline,
                            enough_text=verdict.enough_text,
                            screened_at=verdict.created_at,
                        )
                    )
        yield from page
        last_id = entity_rows[-1][0]
        if remaining is not None:
            remaining -= len(entity_rows)


def _latest_screen_rows(session: Session, entity_ids: Sequence[int]) -> dict[int, ScreenResultRow]:
    if not entity_ids:
        return {}
    rank = (
        sa.func.row_number()
        .over(
            partition_by=ScreenResultRow.entity_id,
            order_by=(ScreenResultRow.created_at.desc(), ScreenResultRow.id.desc()),
        )
        .label("rank")
    )
    ranked = (
        sa.select(ScreenResultRow.id, rank)
        .where(ScreenResultRow.entity_id.in_(list(entity_ids)))
        .subquery()
    )
    stmt = (
        sa.select(ScreenResultRow)
        .join(ranked, ranked.c.id == ScreenResultRow.id)
        .where(ranked.c.rank == 1)
    )
    return {row.entity_id: row for row in session.scalars(stmt)}


def is_screen_owed(engine: Engine, entity_id: int, input_hash: str) -> bool:
    """Return whether ``entity_id`` needs a verdict on the input ``input_hash``; read-only.

    An ``unscreened`` entity always does. A screened one does when its latest ``screen_result``
    was given on another input, or on an unknown one (a verdict older than the work units). A
    screened status without any ``screen_result`` was not set by the screen and is left alone.
    Production caller: ``app.cli.run_screen`` with ``--rescreen-changed``.
    """
    with Session(engine) as session:
        return _is_owed(session, entity_id, input_hash)


def reopen_owed_unit(engine: Engine, entity_id: int, input_hash: str) -> None:
    """Set a ``done`` screen unit back to ``pending`` when a verdict on its input is still owed.

    ``StageRunner`` skips a ``done`` unit, which is wrong for an entity set back to ``unscreened``
    and for text that went A, B and back to A. The check repeats :func:`is_screen_owed`, so work
    another run finished in the meantime stays done. Production caller: ``app.cli.run_screen``.
    """
    with Session(engine) as session, session.begin():
        unit = session.scalar(
            sa.select(WorkUnit).where(
                WorkUnit.stage == _STAGE,
                WorkUnit.unit_key == str(entity_id),
                WorkUnit.input_hash == input_hash,
                WorkUnit.status == DONE,
            )
        )
        if unit is not None and _is_owed(session, entity_id, input_hash):
            unit.status = PENDING


def _is_owed(session: Session, entity_id: int, input_hash: str) -> bool:
    status = session.scalar(sa.select(Entity.status).where(Entity.id == entity_id))
    if status == STATUS_UNSCREENED:
        return True
    if status not in SCREENED_STATUSES:
        return False
    verdict_run = session.scalar(
        sa.select(ScreenResultRow.run_id)
        .where(ScreenResultRow.entity_id == entity_id)
        .order_by(ScreenResultRow.created_at.desc(), ScreenResultRow.id.desc())
        .limit(1)
    )
    if verdict_run is None:
        return False
    # A run screens an entity at most once and a unit keeps the last run that touched it, so this
    # is the verdict's input. The unit's status is not read: the verdict is stored before it.
    verdict_hash = session.scalar(
        sa.select(WorkUnit.input_hash).where(
            WorkUnit.stage == _STAGE,
            WorkUnit.unit_key == str(entity_id),
            WorkUnit.run_id == verdict_run,
        )
    )
    return verdict_hash != input_hash


class _PageText:
    """One page's paragraphs in order, its chunks read ``_CHUNK_BATCH`` rows at a time.

    ``seen`` holds the keys of the paragraphs already in the entity's sample and is shared by its
    pages. A paragraph is marked when its text is taken, not when its chunk is read, so a copy is
    skipped only when another one is shown.
    """

    def __init__(
        self, session: Session, snapshot_id: int, seen: set[bytes], *, strip: bool
    ) -> None:
        self._session = session
        self._snapshot_id = snapshot_id
        self._seen = seen
        self._strip = strip
        self._last_seq: int | None = None
        self._paragraphs: deque[str] = deque()
        self._rest = ""
        self._exhausted = False
        self.excerpt = ""

    def take(self, size: int) -> int:
        """Move up to ``size`` more characters into ``excerpt``; return how many."""
        while len(self._rest) < size:
            if self._paragraphs:
                self._add(self._paragraphs.popleft())
            elif self._exhausted:
                break
            else:
                self._read_batch()
        piece, self._rest = self._rest[:size], self._rest[size:]
        self.excerpt += piece
        return len(piece)

    def _add(self, paragraph: str) -> None:
        key = _paragraph_key(paragraph)
        if key in self._seen:
            return
        self._seen.add(key)
        if self.excerpt or self._rest:
            self._rest += _TEXT_SEPARATOR
        self._rest += paragraph

    def _read_batch(self) -> None:
        stmt = (
            sa.select(ChunkRow.seq, ChunkRow.text)
            .where(ChunkRow.snapshot_id == self._snapshot_id, present_chunk())
            .order_by(ChunkRow.seq)
            .limit(_CHUNK_BATCH)
        )
        if self._last_seq is not None:
            stmt = stmt.where(ChunkRow.seq > self._last_seq)
        rows = self._session.execute(stmt).all()
        self._exhausted = len(rows) < _CHUNK_BATCH
        for seq, text in rows:
            self._last_seq = seq
            for paragraph in _BLANK_LINE.split(text):
                if paragraph.strip() and not (self._strip and _is_skipped(paragraph)):
                    self._paragraphs.append(paragraph)


def _is_skipped(paragraph: str) -> bool:
    """Whether a paragraph is boilerplate, code (SC-06) or a site notice (SCREEN-713)."""
    return is_page_boilerplate(paragraph) or is_code_text(paragraph) or is_site_notice(paragraph)


def _paragraph_key(paragraph: str) -> bytes:
    """Digest of the paragraph without regard to case and spacing."""
    return hashlib.sha256(" ".join(paragraph.split()).casefold().encode()).digest()


def load_entity_text(
    engine: Engine,
    entity_id: int,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> str:
    """Return a sample of at most ``max_chars`` of ``entity_id``'s current pages (SC-03).

    Only current snapshots are read (:func:`core.snapshot_store.latest_snapshot_ids`). Pages take
    turns in the order they were first stored, which a re-fetch does not change. Each turn adds
    the page's next :data:`PAGE_TURN_CHARS` characters, in chunk ``seq`` order, until the bound is
    reached or the pages run out. Site-furniture pages (:func:`core.links.is_deferred_link`) get
    turns only once the other pages have run out. The excerpts are joined with blank lines in page
    order, so the same stored pages always give the same text.

    Paragraphs that :func:`core.page_boilerplate.is_page_boilerplate`,
    :func:`core.page_boilerplate.is_code_text` or :func:`core.site_notice.is_site_notice` flags
    are skipped, unless nothing else is stored. A paragraph already in the sample, from this page
    or another, is not added again (SCREEN-713). An entity with no chunk text yields ``""``.

    Memory: the id and URL of each current page, plus at most ``_CHUNK_BATCH`` chunks for each
    page with text left over, of which there are about ``max_chars / PAGE_TURN_CHARS``, plus one
    32-byte digest for each paragraph in the sample. A page of skipped text is read to its end,
    one batch at a time.
    """
    if max_chars < 1:
        raise ValueError(f"max_chars must be >= 1, got {max_chars}")
    first_stored = (
        sa.select(SnapshotRow.final_url, sa.func.min(SnapshotRow.id).label("first_id"))
        .where(SnapshotRow.entity_id == entity_id)
        .group_by(SnapshotRow.final_url)
        .subquery()
    )
    stmt = (
        sa.select(SnapshotRow.id, SnapshotRow.final_url)
        .join(first_stored, first_stored.c.final_url == SnapshotRow.final_url)
        .where(SnapshotRow.id.in_(latest_snapshot_ids(entity_id)))
        .order_by(first_stored.c.first_id)
    )
    with Session(engine) as session:
        ordinary: list[int] = []
        furniture: list[int] = []
        for snapshot_id, url in session.execute(stmt):
            (furniture if is_deferred_link(url) else ordinary).append(snapshot_id)
        groups = (ordinary, furniture)
        return _sample(session, groups, max_chars, strip=True) or _sample(
            session, groups, max_chars, strip=False
        )


def _sample(
    session: Session, groups: Sequence[Sequence[int]], max_chars: int, *, strip: bool
) -> str:
    """Fill ``max_chars`` round robin over each group's pages, one group after the other."""
    sampled: list[_PageText] = []
    seen: set[bytes] = set()
    room = max_chars
    for group in groups:
        active = [_PageText(session, snapshot_id, seen, strip=strip) for snapshot_id in group]
        while active:
            still_active: list[_PageText] = []
            for page in active:
                gap = len(_TEXT_SEPARATOR) if sampled and not page.excerpt else 0
                if room <= gap:
                    return _TEXT_SEPARATOR.join(p.excerpt for p in sampled)
                first = not page.excerpt
                taken = page.take(min(PAGE_TURN_CHARS, room - gap))
                if not taken:
                    continue
                if first:
                    sampled.append(page)
                room -= taken + gap
                still_active.append(page)
            active = still_active
    return _TEXT_SEPARATOR.join(p.excerpt for p in sampled)
