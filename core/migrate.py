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

from dataclasses import dataclass, field

import sqlalchemy as sa
from sqlalchemy import Engine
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


def plan_additive(engine: Engine, metadata: sa.MetaData | None = None) -> MigrationPlan:
    """Return the ``ADD COLUMN`` statements needed for existing tables; read-only.

    Tables that do not exist yet are left to ``create_all`` and contribute nothing here.
    """
    metadata = Base.metadata if metadata is None else metadata
    inspector = sa.inspect(engine)
    existing = set(inspector.get_table_names())
    plan = MigrationPlan()
    preparer = engine.dialect.identifier_preparer
    for table in metadata.sorted_tables:
        if table.name not in existing:
            continue
        present = {c["name"] for c in inspector.get_columns(table.name)}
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


def migrate_additive(engine: Engine, metadata: sa.MetaData | None = None) -> MigrationPlan:
    """Create missing tables, then add missing nullable columns; return what was issued.

    Raises :class:`MigrationRefused` (before any ``ALTER``) when a missing column is
    ``NOT NULL`` without a server default. Idempotent: a second run issues nothing.
    """
    metadata = Base.metadata if metadata is None else metadata
    metadata.create_all(engine)
    plan = plan_additive(engine, metadata)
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
