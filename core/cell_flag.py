"""Per-cell flag queue for in-production correction (RD-00 / D-017).

A flag says "this cell (entity × criterion) may be wrong, and here is why", raised by a reader or
a process; it replaces operator review with a triage queue. Flags are append-only rows of
``cell_flag`` (who/what raised it in ``source``, timestamped); a resolution is one append-only row
of ``cell_flag_resolution`` (unique per flag), so a flag is closed at most once and nothing is
updated in place. Both tables are ORM tables on :data:`core.runs.Base`, created by
:func:`core.migrate.migrate_additive` like ``support_check``; there is no migration file.

No function here writes any assessment, evidence or support-check row: the stored cell value is
never changed by a flag. Callers: ``landscape flag add|list|resolve`` (:mod:`app.cli`) and the
review server's ``/api/flag``, ``/api/flags`` and ``/api/flag/<id>/resolve``
(:mod:`app.review_server` ``--scope``), which the mosaic's per-cell report-an-issue forms post to.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from core.assessment_store import AssessmentRow, UtcDateTime, not_merged
from core.entity_store import Entity
from core.runs import Base

DEFAULT_SOURCE: Final = "cli"
NO_ASSESSMENT: Final = "none"


class FlagError(ValueError):
    """A refused flag command (unknown entity/criterion/flag, already resolved, empty text)."""


class CellFlagRow(Base):
    """One flag on one cell; append-only."""

    __tablename__ = "cell_flag"
    __table_args__ = (sa.Index("ix_cell_flag_cell", "entity_id", "criterion_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    scope_id: Mapped[str] = mapped_column(sa.String(255))
    entity_id: Mapped[int] = mapped_column(sa.ForeignKey("entity.id"))
    criterion_id: Mapped[str] = mapped_column(sa.String(128))
    reason: Mapped[str] = mapped_column(sa.Text)
    source: Mapped[str] = mapped_column(sa.String(128))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=lambda: datetime.now(UTC))


class CellFlagResolutionRow(Base):
    """The one resolution of one flag; append-only, unique per flag."""

    __tablename__ = "cell_flag_resolution"

    id: Mapped[int] = mapped_column(primary_key=True)
    flag_id: Mapped[int] = mapped_column(sa.ForeignKey("cell_flag.id"), unique=True)
    note: Mapped[str] = mapped_column(sa.Text)
    source: Mapped[str] = mapped_column(sa.String(128))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=lambda: datetime.now(UTC))


@dataclass(frozen=True)
class QueueItem:
    """One flag as listed in the triage queue."""

    id: int
    entity_id: int
    entity_name: str
    criterion_id: str
    status: str
    reason: str
    source: str
    created_at: datetime
    age_days: int
    cell_flags: int
    resolved: bool
    resolution: str | None

    def line(self) -> str:
        state = "resolved" if self.resolved else "open"
        return (
            f"flag {self.id} {state} entity {self.entity_id} {self.entity_name} criterion"
            f" {self.criterion_id} status {self.status} age {self.age_days}d flags"
            f" {self.cell_flags}: {self.reason}"
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "entity_id": self.entity_id,
            "entity_name": self.entity_name,
            "criterion_id": self.criterion_id,
            "status": self.status,
            "reason": self.reason,
            "source": self.source,
            "created_at": self.created_at.isoformat(),
            "age_days": self.age_days,
            "cell_flags": self.cell_flags,
            "resolved": self.resolved,
            "resolution": self.resolution,
        }


def _text(value: str, what: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise FlagError(f"{what} must not be empty")
    return stripped


_ENTITY_ID = re.compile(r"[0-9]{1,18}")


def find_entity(engine: Engine, scope_id: str, ref: str) -> Entity:
    """The entity of ``scope_id`` with id ``ref`` (1-18 ASCII digits) or exact name ``ref``.

    Anything else (empty, non-ASCII digits, out-of-range ids, lookup errors) is a FlagError.
    """
    if not ref:
        raise FlagError("entity is required")
    where = Entity.id == int(ref) if _ENTITY_ID.fullmatch(ref) else Entity.name == ref
    try:
        with Session(engine) as session:
            stmt = sa.select(Entity).where(Entity.scope_id == scope_id, where)
            rows = session.scalars(stmt).all()
            session.expunge_all()
    except (sa.exc.SQLAlchemyError, ValueError, OverflowError) as exc:
        raise FlagError(f"cannot look up entity {ref!r} in scope {scope_id}") from exc
    if len(rows) != 1:
        kind = "unknown" if not rows else "ambiguous"
        raise FlagError(f"{kind} entity {ref!r} in scope {scope_id}")
    return rows[0]


def add_flag(
    engine: Engine,
    scope_id: str,
    entity_ref: str,
    criterion_id: str,
    criteria: set[str],
    reason: str,
    source: str = DEFAULT_SOURCE,
) -> int:
    """Append one flag on (entity, criterion); refuse unknown entity/criterion or empty text."""
    if criterion_id not in criteria:
        raise FlagError(f"unknown criterion {criterion_id!r}")
    reason = _text(reason, "reason")
    source = _text(source, "source")
    entity = find_entity(engine, scope_id, entity_ref)
    with Session(engine) as session, session.begin():
        row = CellFlagRow(
            scope_id=scope_id,
            entity_id=entity.id,
            criterion_id=criterion_id,
            reason=reason,
            source=source,
        )
        session.add(row)
        session.flush()
        return row.id


def resolve_flag(
    engine: Engine, flag_id: int, note: str, source: str = DEFAULT_SOURCE, *, scope_id: str
) -> None:
    """Append the resolution of ``flag_id`` in ``scope_id``; refuse an unknown or resolved flag.

    A flag of another scope is unknown. A concurrent resolution that lands between the check and
    the commit trips the unique ``flag_id`` and is refused as already resolved.
    """
    note = _text(note, "note")
    try:
        with Session(engine) as session, session.begin():
            flag = session.get(CellFlagRow, flag_id)
            if flag is None or flag.scope_id != scope_id:
                raise FlagError(f"unknown flag {flag_id}")
            done = session.scalar(
                sa.select(CellFlagResolutionRow.id).where(CellFlagResolutionRow.flag_id == flag_id)
            )
            if done is not None:
                raise FlagError(f"flag {flag_id} already resolved")
            session.add(CellFlagResolutionRow(flag_id=flag_id, note=note, source=source))
    except IntegrityError:
        raise FlagError(f"flag {flag_id} already resolved") from None


def age_days(created: datetime, now: datetime) -> int:
    """Whole days between ``created`` and ``now`` (never negative)."""
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return max(0, (now - created).days)


def queue(
    engine: Engine, scope_id: str, *, open_only: bool = False, now: datetime | None = None
) -> list[QueueItem]:
    """The flags of ``scope_id`` in id order with cell status and per-cell flag count; read-only.

    ``status`` is the latest assessment of the cell (highest ``created_at``, then ``id``, over all
    rubric versions), ``none`` when the cell has none. ``cell_flags`` counts all flags of the cell.
    """
    now = now or datetime.now(UTC)
    f, r = CellFlagRow, CellFlagResolutionRow
    with Session(engine) as session:
        rows = session.execute(
            sa.select(f, Entity.name, r.note)
            .join(Entity, Entity.id == f.entity_id)
            .outerjoin(r, r.flag_id == f.id)
            .where(f.scope_id == scope_id)
            .order_by(f.id)
        ).all()
        counts: dict[tuple[int, str], int] = {}
        for flag, _, _ in rows:
            key = (flag.entity_id, flag.criterion_id)
            counts[key] = counts.get(key, 0) + 1
        statuses: dict[tuple[int, str], str] = {}
        for key in counts:
            status = session.scalar(
                sa.select(AssessmentRow.status)
                .where(
                    AssessmentRow.entity_id == key[0],
                    AssessmentRow.criterion_id == key[1],
                    not_merged(AssessmentRow.entity_id),
                )
                .order_by(AssessmentRow.created_at.desc(), AssessmentRow.id.desc())
                .limit(1)
            )
            statuses[key] = status or NO_ASSESSMENT
    items = []
    for flag, name, note in rows:
        if open_only and note is not None:
            continue
        key = (flag.entity_id, flag.criterion_id)
        items.append(
            QueueItem(
                id=flag.id,
                entity_id=flag.entity_id,
                entity_name=name,
                criterion_id=flag.criterion_id,
                status=statuses[key],
                reason=flag.reason,
                source=flag.source,
                created_at=flag.created_at,
                age_days=age_days(flag.created_at, now),
                cell_flags=counts[key],
                resolved=note is not None,
                resolution=note,
            )
        )
    return items
