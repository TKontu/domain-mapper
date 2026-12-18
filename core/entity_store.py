"""``entity`` rows: one resolved organisation per scope and primary domain (RV-02, CR-04).

ARCHITECTURE.md §5 lists ``entity(id, scope_id, group_id, name, primary_domain, status,
created_run)``. Rows are written by :func:`core.resolve.apply_resolution`; ``(scope_id,
primary_domain)`` is unique so a rerun reuses an existing entity instead of duplicating it.
:func:`iter_entities` streams the rows of one scope for the crawl and screen stages, keyset-paged
by id and optionally filtered by status.

``scope_id`` is the scope pack id (``scope.yaml`` ``id``). ``group_id`` (no FK: groups/GLEIF are a
later item) and ``created_run`` are nullable. New rows start ``status = "unscreened"``.
Migrations remain a separate item; ``core.runs.create_all`` creates the table.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Mapped, Session, mapped_column

from core.runs import Base

STATUS_UNSCREENED = "unscreened"
STATUS_MERGED = "merged"
"""Set by :mod:`core.entity_merge` on a folded entity; its leftover cells leave the current view."""

DEFAULT_BATCH = 500
"""Entity rows fetched per page by :func:`iter_entities`."""


@dataclass(frozen=True, slots=True)
class EntityRef:
    """Identity, name, homepage host and status of one entity, read by :func:`iter_entities`."""

    id: int
    primary_domain: str
    name: str
    status: str


class Entity(Base):
    """One resolved entity within a scope."""

    __tablename__ = "entity"
    __table_args__ = (sa.UniqueConstraint("scope_id", "primary_domain"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    scope_id: Mapped[str] = mapped_column(sa.String(255))
    group_id: Mapped[int | None] = mapped_column()
    name: Mapped[str] = mapped_column(sa.Text)
    primary_domain: Mapped[str] = mapped_column(sa.String(255))
    status: Mapped[str] = mapped_column(sa.String(32))
    created_run: Mapped[int | None] = mapped_column()
    merged_into: Mapped[int | None] = mapped_column()
    """RD-00: the entity this one was folded into (:mod:`core.entity_merge`); None if not merged."""


def not_merged_entity() -> sa.ColumnElement[bool]:
    """RV-07: true for an entity not folded into another (``merged_into`` unset).

    The one predicate for entity-list readers; :func:`core.assessment_store.not_merged`
    builds on it.
    """
    return Entity.merged_into.is_(None)


def entity_ids_with_status(status: str) -> sa.Select[int]:
    """STATUS-778: ids of the unmerged entities with ``status``, as a subquery for a paged reader.

    Callers: :func:`core.digest.iter_digests` and ``landscape assess --all --status``.
    """
    return sa.select(Entity.id).where(Entity.status == status, not_merged_entity())


def _validate_non_blank_str(name: str, value: object) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-blank string")


def _validate_positive_int(name: str, value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be an integer >= 1, got {value!r}")


def scope_entity_ids(session: Session, scope_id: str) -> list[int]:
    """Ids of the unmerged entities of ``scope_id`` in id order (``presence-extract`` all mode)."""
    _validate_non_blank_str("scope_id", scope_id)
    stmt = (
        sa.select(Entity.id)
        .where(Entity.scope_id == scope_id, not_merged_entity())
        .order_by(Entity.id)
    )
    return list(session.scalars(stmt))


def iter_entities(
    engine: Engine,
    scope_id: str,
    *,
    batch: int = DEFAULT_BATCH,
    limit: int | None = None,
    status: str | None = None,
    exclude_status: str | None = None,
    include_merged: bool = False,
) -> Iterator[EntityRef]:
    """Yield the entities of ``scope_id`` in id order, at most ``limit`` when given.

    Rows are read by keyset (``id > last``, ``LIMIT batch``) in short-lived sessions, so memory
    holds one page, not the whole scope. ``batch`` and ``limit`` must be positive. ``status``
    restricts the page to rows with that status (``None`` yields every status);
    ``exclude_status`` leaves out rows with that status, in the query, so ``limit`` counts only
    the rows yielded. Entities merged into another (RV-07) are skipped unless
    ``include_merged``.

    Production caller: ``landscape crawl`` (:func:`app.cli.run_crawl`); with no ``--url`` it
    crawls one homepage per yielded entity and passes ``exclude_status="out_of_scope"`` (SO-11).
    ``landscape screen`` passes ``status="unscreened"``.
    """
    _validate_non_blank_str("scope_id", scope_id)
    _validate_positive_int("batch", batch)
    if limit is not None:
        _validate_positive_int("limit", limit)
    if status is not None:
        _validate_non_blank_str("status", status)
    if exclude_status is not None:
        _validate_non_blank_str("exclude_status", exclude_status)
    if not isinstance(include_merged, bool):
        raise ValueError(f"include_merged must be a bool, got {type(include_merged).__name__}")
    return _iter_entities(
        engine,
        scope_id,
        batch=batch,
        limit=limit,
        status=status,
        exclude_status=exclude_status,
        include_merged=include_merged,
    )


def count_entities_by_status(engine: Engine, scope_id: str) -> dict[str, int]:
    """Entities of ``scope_id`` per status, in status order (one read-only ``GROUP BY`` query).

    Production callers (SC-05): ``landscape attributes-extract --all``, ``landscape
    attributes-candidates`` and ``assess_pairs`` in ``scripts/live_m1_run.py``.
    """
    _validate_non_blank_str("scope_id", scope_id)
    stmt = (
        sa.select(Entity.status, sa.func.count())
        .where(Entity.scope_id == scope_id, not_merged_entity())
        .group_by(Entity.status)
    )
    with Session(engine) as session:
        # Sorted here, not in SQL: the order must not depend on the database collation.
        return dict(sorted((status, count) for status, count in session.execute(stmt)))


def undecided_line(
    counts: Mapping[str, int], *, decided: Collection[str], advice: str
) -> str | None:
    """The SC-05 line for entities whose status is not in ``decided``; ``None`` without any.

    Undecided is computed by exclusion, so a status added later is counted too. Same callers as
    :func:`count_entities_by_status`; ``advice`` says what that caller offers instead.
    """
    if not isinstance(advice, str):
        raise ValueError(f"advice must be a string, got {type(advice).__name__}")
    if not isinstance(counts, Mapping):
        raise ValueError(f"counts must be a mapping, got {type(counts).__name__}")
    for status, count in counts.items():
        if not isinstance(status, str) or not status.strip():
            raise ValueError("counts keys must be non-blank strings")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError(f"count for {status!r} must be an integer >= 0, got {count!r}")
    undecided = {s: n for s, n in sorted(counts.items()) if n and s not in decided}
    if not undecided:
        return None
    parts = ", ".join(f"{status}: {n}" for status, n in undecided.items())
    return f"skipped {sum(undecided.values())} undecided entities ({parts}); {advice}"


def _iter_entities(
    engine: Engine,
    scope_id: str,
    *,
    batch: int,
    limit: int | None,
    status: str | None,
    exclude_status: str | None = None,
    include_merged: bool = False,
) -> Iterator[EntityRef]:
    last_id = 0
    remaining = limit
    while remaining is None or remaining > 0:
        page_size = batch if remaining is None else min(batch, remaining)
        stmt = (
            sa.select(Entity.id, Entity.primary_domain, Entity.name, Entity.status)
            .where(Entity.scope_id == scope_id, Entity.id > last_id)
            .order_by(Entity.id)
            .limit(page_size)
        )
        if status is not None:
            stmt = stmt.where(Entity.status == status)
        if exclude_status is not None:
            stmt = stmt.where(Entity.status != exclude_status)
        if not include_merged:
            stmt = stmt.where(not_merged_entity())
        with Session(engine) as session:
            rows = list(session.execute(stmt))
        if not rows:
            return
        for entity_id, primary_domain, name, stored in rows:
            yield EntityRef(id=entity_id, primary_domain=primary_domain, name=name, status=stored)
        last_id = rows[-1][0]
        if remaining is not None:
            remaining -= len(rows)
