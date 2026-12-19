"""Additive, idempotent schema migration for databases created by an older schema (CV-04b).

:func:`migrate_additive` runs ``Base.metadata.create_all`` (missing tables) and then, per mapped
table that already exists, compares the ORM columns with ``sa.inspect`` reflection and issues
``ALTER TABLE ... ADD COLUMN`` for each missing column that is safe to add: nullable, or carrying
a server default. A missing ``NOT NULL`` column without a server default is refused and reported
in :attr:`MigrationPlan.refused`, never added. Indexes declared on added columns are created.

Generic over the metadata: a column added to any model later is covered without editing this
module. A second run issues no statements.

Limits (documented, not silently handled): foreign-key and check constraints on an added column
are not created. SQLite cannot add them through ``ALTER TABLE``; the plain column is added on both
dialects so behaviour is the same. Alembic and data backfill are out of scope.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.schema import CreateColumn

from core.runs import Base


class MigrationRefused(RuntimeError):
    """One or more missing columns cannot be added additively."""


@dataclass
class MigrationPlan:
    """Statements a migration issues (or would issue) and the columns it refuses to add."""

    statements: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)
    indexes: list[sa.Index] = field(default_factory=list)


def _validate_engine_and_metadata(engine: object, metadata: object) -> tuple[Engine, sa.MetaData]:
    if not isinstance(engine, Engine):
        raise ValueError(f"engine must be a SQLAlchemy Engine, got {type(engine).__name__}")
    if metadata is None:
        return engine, Base.metadata
    if not isinstance(metadata, sa.MetaData):
        raise ValueError(
            f"metadata must be a SQLAlchemy MetaData or None, got {type(metadata).__name__}"
        )
    return engine, metadata


def widen_statements(
    dialect: sa.engine.Dialect, table: sa.Table, reflected: Mapping[str, Any]
) -> list[str]:
    """``ALTER COLUMN ... TYPE`` for string columns the ORM declares longer than the database.

    Widening a VARCHAR keeps every stored value, so it is additive. SQLite does not enforce
    VARCHAR lengths and cannot alter a column type, so it gets no statement.
    """
    if not isinstance(dialect, sa.engine.Dialect):
        raise ValueError(f"dialect must be a SQLAlchemy Dialect, got {type(dialect).__name__}")
    if not isinstance(table, sa.Table):
        raise ValueError(f"table must be a SQLAlchemy Table, got {type(table).__name__}")
    if not isinstance(reflected, Mapping):
        raise ValueError(f"reflected must be a Mapping, got {type(reflected).__name__}")
    if dialect.name == "sqlite":
        return []
    preparer = dialect.identifier_preparer
    out: list[str] = []
    for column in table.columns:
        info = reflected.get(column.name)
        if info is None or not isinstance(column.type, sa.String) or column.type.length is None:
            continue
        old = getattr(info["type"], "length", None)
        if old is None or old >= column.type.length:
            continue
        out.append(
            f"ALTER TABLE {preparer.format_table(table)} ALTER COLUMN "
            f"{preparer.format_column(column)} TYPE {column.type.compile(dialect=dialect)}"
        )
    return out


def plan_additive(engine: Engine, metadata: sa.MetaData | None = None) -> MigrationPlan:
    """Return the ``ADD COLUMN`` statements needed for existing tables; read-only.

    Tables that do not exist yet are left to ``create_all`` and contribute nothing here.
    """
    engine, resolved_metadata = _validate_engine_and_metadata(engine, metadata)
    inspector = sa.inspect(engine)
    existing = set(inspector.get_table_names())
    plan = MigrationPlan()
    preparer = engine.dialect.identifier_preparer
    for table in resolved_metadata.sorted_tables:
        if table.name not in existing:
            continue
        reflected = {c["name"]: c for c in inspector.get_columns(table.name)}
        present = set(reflected)
        plan.statements.extend(widen_statements(engine.dialect, table, reflected))
        added: set[str] = set()
        for column in table.columns:
            if column.name in present:
                continue
            if not column.nullable and column.server_default is None:
                plan.refused.append(f"{table.name}.{column.name}")
                continue
            ddl = str(CreateColumn(column).compile(dialect=engine.dialect))
            plan.statements.append(f"ALTER TABLE {preparer.format_table(table)} ADD COLUMN {ddl}")
            added.add(column.name)
        plan.indexes.extend(idx for idx in table.indexes if added & {c.name for c in idx.columns})
    return plan


READABLE_WITHOUT = "readable_without"
"""``Table.info`` key of a table whose readers take its absence for "nothing stored"."""


def migrate_or_read(engine: Engine) -> None:
    """:func:`migrate_additive` for a caller that may only read.

    A store that cannot be changed (opened read-only) is accepted when all it lacks is tables marked
    :data:`READABLE_WITHOUT` (PARTLY-781); otherwise the error of the migration is raised. Callers:
    ``_open_engine`` and ``landscape resolve`` without ``--apply`` (:mod:`app.cli`), and the flag
    store of :mod:`app.review_server`."""
    try:
        migrate_additive(engine)
    except SQLAlchemyError:
        present = set(sa.inspect(engine).get_table_names())
        missing = [t for t in Base.metadata.tables.values() if t.name not in present]
        plan = plan_additive(engine)
        needed = [t for t in missing if not t.info.get(READABLE_WITHOUT)]
        if needed or plan.statements or plan.refused:
            raise


def migrate_additive(engine: Engine, metadata: sa.MetaData | None = None) -> MigrationPlan:
    """Create missing tables, then add missing nullable columns; return what was issued.

    Raises :class:`MigrationRefused` (before any ``ALTER``) when a missing column is
    ``NOT NULL`` without a server default. Idempotent: a second run issues nothing.
    """
    engine, resolved_metadata = _validate_engine_and_metadata(engine, metadata)
    resolved_metadata.create_all(engine)
    plan = plan_additive(engine, resolved_metadata)
    if plan.refused:
        raise MigrationRefused(
            "cannot add NOT NULL column(s) without a default: " + ", ".join(plan.refused)
        )
    if plan.statements:
        with engine.begin() as conn:
            for statement in plan.statements:
                conn.execute(sa.text(statement))
            for idx in plan.indexes:
                idx.create(conn, checkfirst=True)
    return plan
