"""``entity_brief`` and ``offering`` rows for stages 7a/7b (CV-04, decision D-009).

ARCHITECTURE.md §5: an entity brief (what the entity is, from its whole-site digest) and its
offering inventory (one row per pack-declared offering the entity offers, with a relation) are
append-only. :func:`record_entity_brief` writes one brief and all its offerings in one
transaction; :func:`current_briefs` is the read-only current view, the latest brief per entity
with its offerings, streamed in bounded batches. There is no update or delete path.

Enum-like columns (``path``, ``relation``) are strings guarded by CHECK constraints, as in
``core.assessment_store``. Tables live on ``core.runs.Base``, so ``core.runs.create_all`` creates
them; there is no migration helper, so an existing database does not gain these tables or the new
``assessment``/``evidence`` columns (schema migrations remain a separate item).

Production caller: CV-05 ``landscape understand`` (``core.understand.store_understanding``).
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, get_args

import sqlalchemy as sa
from sqlalchemy import Dialect, Engine
from sqlalchemy.orm import Mapped, Session, mapped_column
from sqlalchemy.types import TypeDecorator

from core.runs import Base
from core.scope_pack import Relation

PATHS: Final[tuple[str, ...]] = ("long", "map_reduce")
# Single source: the pack schema Relation literal (ARCHITECTURE.md glossary "Offering").
RELATIONS: Final[tuple[str, ...]] = get_args(Relation)

_IN_CHUNK: Final = 500


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _in(column: str, values: Sequence[str]) -> str:
    return "{} IN ({})".format(column, ", ".join(f"'{v}'" for v in values))


class _UtcDateTime(TypeDecorator[datetime]):
    """Aware UTC datetimes; same contract as ``core.assessment_store.UtcDateTime``."""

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


class EntityBriefRow(Base):
    """One entity brief from one digest; append-only."""

    __tablename__ = "entity_brief"
    __table_args__ = (sa.CheckConstraint(_in("path", PATHS), name="ck_entity_brief_path"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    # Indexed without a foreign key, like assessment.entity_id.
    entity_id: Mapped[int] = mapped_column(index=True)
    digest_sha256: Mapped[str] = mapped_column(sa.String(64))
    summary: Mapped[str] = mapped_column(sa.Text)
    roles_json: Mapped[str] = mapped_column(sa.Text)
    customers: Mapped[str | None] = mapped_column(sa.Text)
    site_kind: Mapped[str | None] = mapped_column(sa.String(64))
    coverage_json: Mapped[str] = mapped_column(sa.Text)
    path: Mapped[str] = mapped_column(sa.String(16))
    model: Mapped[str] = mapped_column(sa.String(128))
    prompt_version: Mapped[str] = mapped_column(sa.String(64))
    run_id: Mapped[int] = mapped_column(sa.ForeignKey("run.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(_UtcDateTime(), default=_utcnow)
    # BO-10: pack offering hash the brief was built against; NULL on briefs from before BO-10.
    offering_hash: Mapped[str | None] = mapped_column(sa.String(64), nullable=True)
    # BO-15: digest character cap the brief was built with; NULL = before this column, read as
    # core.digest.DEFAULT_CAP.
    digest_cap: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)


class OfferingRow(Base):
    """One offering-inventory item of a brief; append-only."""

    __tablename__ = "offering"
    __table_args__ = (sa.CheckConstraint(_in("relation", RELATIONS), name="ck_offering_relation"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    entity_brief_id: Mapped[int] = mapped_column(sa.ForeignKey("entity_brief.id"), index=True)
    entity_id: Mapped[int] = mapped_column(index=True)
    offering_id: Mapped[str] = mapped_column(sa.String(128))
    label: Mapped[str] = mapped_column(sa.Text)
    relation: Mapped[str] = mapped_column(sa.String(32))
    confidence: Mapped[str] = mapped_column(sa.String(16))
    markers_json: Mapped[str] = mapped_column(sa.Text)
    verifier_json: Mapped[str] = mapped_column(sa.Text)
    created_at: Mapped[datetime] = mapped_column(_UtcDateTime(), default=_utcnow)


@dataclass(frozen=True)
class BriefInput:
    """Values for one new brief; ``created_at`` defaults to now."""

    entity_id: int
    digest_sha256: str
    summary: str
    roles_json: str
    customers: str | None
    site_kind: str | None
    coverage_json: str
    path: str
    model: str
    prompt_version: str
    run_id: int
    created_at: datetime | None = None
    offering_hash: str | None = None
    digest_cap: int | None = None


@dataclass(frozen=True)
class OfferingInput:
    """Values for one offering of a new brief."""

    offering_id: str
    label: str
    relation: str
    confidence: str
    markers_json: str
    verifier_json: str


@dataclass(frozen=True)
class CurrentOffering:
    id: int
    offering_id: str
    label: str
    relation: str
    confidence: str
    markers_json: str
    verifier_json: str


@dataclass(frozen=True)
class CurrentBrief:
    """The latest brief for one entity with its offerings (in insertion order)."""

    id: int
    entity_id: int
    digest_sha256: str
    summary: str
    roles_json: str
    customers: str | None
    site_kind: str | None
    coverage_json: str
    path: str
    model: str
    prompt_version: str
    run_id: int
    created_at: datetime
    offerings: tuple[CurrentOffering, ...]
    offering_hash: str | None = None
    digest_cap: int | None = None


def _validate_positive_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be an integer >= 1, got {value!r}")
    return value


def _validate_non_blank_line(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-blank string")
    if "\r" in value or "\n" in value:
        raise ValueError(f"{name} must not contain CR or LF characters")
    return value


def _validate_str(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string, got {type(value).__name__}")
    return value


def _validate_optional_str(value: object, name: str) -> str | None:
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{name} must be a string or None, got {type(value).__name__}")
    return value


def _validate_aware_datetime(value: object, name: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime or None")
    return value


def _validate_brief_input(brief: object) -> BriefInput:
    if not isinstance(brief, BriefInput):
        raise ValueError(f"brief must be a BriefInput, got {type(brief).__name__}")
    _validate_positive_int(brief.entity_id, "brief.entity_id")
    _validate_positive_int(brief.run_id, "brief.run_id")
    _validate_non_blank_line(brief.digest_sha256, "brief.digest_sha256")
    _validate_non_blank_line(brief.model, "brief.model")
    _validate_non_blank_line(brief.prompt_version, "brief.prompt_version")
    _validate_str(brief.summary, "brief.summary")
    _validate_str(brief.roles_json, "brief.roles_json")
    _validate_str(brief.coverage_json, "brief.coverage_json")
    _validate_optional_str(brief.customers, "brief.customers")
    _validate_optional_str(brief.site_kind, "brief.site_kind")
    if brief.offering_hash is not None:
        _validate_non_blank_line(brief.offering_hash, "brief.offering_hash")
    if brief.digest_cap is not None:
        _validate_positive_int(brief.digest_cap, "brief.digest_cap")
    if not isinstance(brief.path, str) or brief.path not in PATHS:
        raise ValueError(f"brief.path must be one of {', '.join(PATHS)}, got {brief.path!r}")
    _validate_aware_datetime(brief.created_at, "brief.created_at")
    return brief


def _validate_offering_input(item: object) -> OfferingInput:
    if not isinstance(item, OfferingInput):
        raise ValueError(f"offering must be an OfferingInput, got {type(item).__name__}")
    _validate_non_blank_line(item.offering_id, "offering.offering_id")
    _validate_non_blank_line(item.confidence, "offering.confidence")
    _validate_str(item.label, "offering.label")
    _validate_str(item.markers_json, "offering.markers_json")
    _validate_str(item.verifier_json, "offering.verifier_json")
    if not isinstance(item.relation, str) or item.relation not in RELATIONS:
        raise ValueError(
            f"offering.relation must be one of {', '.join(RELATIONS)}, got {item.relation!r}"
        )
    return item


def _validate_offerings(offerings: object) -> list[OfferingInput]:
    if isinstance(offerings, (str, bytes, bytearray)) or not isinstance(offerings, Sequence):
        raise ValueError("offerings must be a sequence of OfferingInput")
    return [_validate_offering_input(item) for item in offerings]


def _validate_entity_ids(entity_ids: object) -> list[int]:
    if isinstance(entity_ids, (str, bytes, bytearray)) or not isinstance(entity_ids, Sequence):
        raise ValueError("entity_ids must be a sequence of integers >= 1")
    return [_validate_positive_int(eid, "entity_id") for eid in entity_ids]


def record_entity_brief(
    session: Session, brief: BriefInput, offerings: Sequence[OfferingInput]
) -> int:
    """Append one brief and its offerings in one transaction on ``session``; return the brief id.

    Any database error rolls the whole write back, so no brief is stored without its offerings.
    """
    valid_brief = _validate_brief_input(brief)
    valid_offerings = _validate_offerings(offerings)
    created_at = valid_brief.created_at or _utcnow()
    with session.begin():
        row = EntityBriefRow(
            entity_id=valid_brief.entity_id,
            digest_sha256=valid_brief.digest_sha256,
            summary=valid_brief.summary,
            roles_json=valid_brief.roles_json,
            customers=valid_brief.customers,
            site_kind=valid_brief.site_kind,
            coverage_json=valid_brief.coverage_json,
            path=valid_brief.path,
            model=valid_brief.model,
            prompt_version=valid_brief.prompt_version,
            run_id=valid_brief.run_id,
            created_at=created_at,
            offering_hash=valid_brief.offering_hash,
            digest_cap=valid_brief.digest_cap,
        )
        session.add(row)
        session.flush()
        brief_id: int = row.id
        for item in valid_offerings:
            session.add(
                OfferingRow(
                    entity_brief_id=brief_id,
                    entity_id=valid_brief.entity_id,
                    offering_id=item.offering_id,
                    label=item.label,
                    relation=item.relation,
                    confidence=item.confidence,
                    markers_json=item.markers_json,
                    verifier_json=item.verifier_json,
                    created_at=created_at,
                )
            )
        return brief_id


def current_briefs(
    engine: Engine, entity_ids: Sequence[int] | None = None, batch: int = 500
) -> Iterator[CurrentBrief]:
    """Yield the latest brief per entity with its offerings, ordered by entity id; read-only.

    Latest is the highest ``created_at``, ties broken by the highest ``id``. Rows are fetched
    ``batch`` at a time with each batch's offerings, so at most one batch is held. An empty
    ``entity_ids`` yields nothing without querying.
    """
    _validate_positive_int(batch, "batch")
    ids: list[int] | None = None
    if entity_ids is not None:
        ids = _validate_entity_ids(entity_ids)
        if not ids:
            return iter(())
    return _iter_current(engine, ids, batch)


def _iter_current(
    engine: Engine, entity_ids: Sequence[int] | None, batch: int
) -> Iterator[CurrentBrief]:
    b = EntityBriefRow
    rank = (
        sa.func.row_number()
        .over(partition_by=b.entity_id, order_by=(b.created_at.desc(), b.id.desc()))
        .label("rank")
    )
    inner = sa.select(b.id, rank)
    if entity_ids is not None:
        inner = inner.where(b.entity_id.in_(list(entity_ids)))
    ranked = inner.subquery()
    table = EntityBriefRow.__table__
    stmt = (
        sa.select(table)
        .join(ranked, ranked.c.id == table.c.id)
        .where(ranked.c.rank == 1)
        .order_by(table.c.entity_id)
        .execution_options(yield_per=batch)
    )
    with Session(engine) as session:
        for part in session.execute(stmt).partitions():
            rows = list(part)
            offerings = _offerings_for(session, [row.id for row in rows])
            for row in rows:
                yield CurrentBrief(
                    id=row.id,
                    entity_id=row.entity_id,
                    digest_sha256=row.digest_sha256,
                    summary=row.summary,
                    roles_json=row.roles_json,
                    customers=row.customers,
                    site_kind=row.site_kind,
                    coverage_json=row.coverage_json,
                    path=row.path,
                    model=row.model,
                    prompt_version=row.prompt_version,
                    run_id=row.run_id,
                    created_at=row.created_at,
                    offerings=tuple(offerings.get(row.id, ())),
                    offering_hash=row.offering_hash,
                    digest_cap=row.digest_cap,
                )


def _offerings_for(session: Session, brief_ids: list[int]) -> dict[int, list[CurrentOffering]]:
    out: dict[int, list[CurrentOffering]] = {}
    o = OfferingRow
    for start in range(0, len(brief_ids), _IN_CHUNK):
        chunk = brief_ids[start : start + _IN_CHUNK]
        for row in session.scalars(
            sa.select(o).where(o.entity_brief_id.in_(chunk)).order_by(o.entity_brief_id, o.id)
        ):
            out.setdefault(row.entity_brief_id, []).append(
                CurrentOffering(
                    id=row.id,
                    offering_id=row.offering_id,
                    label=row.label,
                    relation=row.relation,
                    confidence=row.confidence,
                    markers_json=row.markers_json,
                    verifier_json=row.verifier_json,
                )
            )
    return out
