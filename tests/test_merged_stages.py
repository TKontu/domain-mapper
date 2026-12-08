"""RV-07: entity-list readers that drive pipeline stages skip entities merged into another."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.cli import _count_entities_without_brief
from core.entity_store import count_entities_by_status, iter_entities, scope_entity_ids
from tests.test_understand import engine, seed  # noqa: F401


def _merged_pair(engine):  # noqa: F811
    t, _ = seed(engine, "keep", {})
    s, _ = seed(engine, "dup", {})
    with engine.begin() as conn:
        conn.execute(
            sa.text("UPDATE entity SET status = 'merged', merged_into = :t WHERE id = :s"),
            {"t": t, "s": s},
        )
    return t, s


def test_iter_entities_skips_merged(engine) -> None:  # noqa: F811
    t, s = _merged_pair(engine)
    assert [r.id for r in iter_entities(engine, "example")] == [t]
    assert [r.id for r in iter_entities(engine, "example", include_merged=True)] == [t, s]


def test_count_entities_by_status_skips_merged(engine) -> None:  # noqa: F811
    _merged_pair(engine)
    assert count_entities_by_status(engine, "example") == {"in_scope": 1}


def test_scope_entity_ids_skips_merged(engine) -> None:  # noqa: F811
    t, _ = _merged_pair(engine)
    with Session(engine) as session:
        assert scope_entity_ids(session, "example") == [t]


def test_count_without_brief_skips_merged(engine) -> None:  # noqa: F811
    _merged_pair(engine)
    assert _count_entities_without_brief(engine) == 1
