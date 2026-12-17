"""Tests for the read-only entity pager :func:`core.entity_store.iter_entities` (CR-04).

Offline: a temp SQLite file, entities inserted directly. The pager must page by id (keyset),
filter by scope id, keep id order and honour ``limit`` without holding every row at once.
"""

from __future__ import annotations

import tempfile
import unittest
from unittest import mock

import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.entity_store import (
    STATUS_UNSCREENED,
    Entity,
    count_entities_by_status,
    iter_entities,
    scope_entity_ids,
    undecided_line,
)
from core.runs import create_all


class IterEntitiesTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.engine = sa.create_engine(f"sqlite:///{tmp.name}/dm.sqlite")
        self.addCleanup(self.engine.dispose)
        create_all(self.engine)

    def seed(self, rows: list[tuple[str, str]]) -> list[int]:
        """Insert ``(scope_id, primary_domain)`` in order; return the assigned ids."""
        ids: list[int] = []
        with Session(self.engine) as session, session.begin():
            for scope_id, domain in rows:
                entity = Entity(
                    scope_id=scope_id,
                    name=domain,
                    primary_domain=domain,
                    status=STATUS_UNSCREENED,
                )
                session.add(entity)
                session.flush()
                ids.append(entity.id)
        return ids

    def collect(self, scope_id: str = "example", **kwargs: int | None) -> list[tuple[int, str]]:
        return [(e.id, e.primary_domain) for e in iter_entities(self.engine, scope_id, **kwargs)]

    def test_filters_scope_and_keeps_id_order_across_pages(self) -> None:
        ids = self.seed(
            [
                ("example", "a.example.com"),
                ("other", "b.example.com"),
                ("example", "c.example.com"),
                ("example", "d.example.com"),
                ("other", "e.example.com"),
                ("example", "f.example.com"),
            ]
        )
        expected = [
            (ids[0], "a.example.com"),
            (ids[2], "c.example.com"),
            (ids[3], "d.example.com"),
            (ids[5], "f.example.com"),
        ]
        # batch 2 walks several keyset pages, including a full 2-row page and a partial one.
        self.assertEqual(self.collect(batch=2), expected)
        self.assertEqual(self.collect(batch=500), expected)

    def test_exact_page_boundary_returns_every_row_once(self) -> None:
        ids = self.seed([("example", f"h{i}.example.com") for i in range(4)])
        self.assertEqual(
            [entity_id for entity_id, _ in self.collect(batch=2)],
            ids,
        )

    def test_limit_stops_at_n_in_id_order(self) -> None:
        ids = self.seed([("example", f"h{i}.example.com") for i in range(5)])
        self.assertEqual(
            [entity_id for entity_id, _ in self.collect(batch=2, limit=3)],
            ids[:3],
        )
        self.assertEqual([entity_id for entity_id, _ in self.collect(batch=2, limit=1)], ids[:1])
        self.assertEqual(
            [entity_id for entity_id, _ in self.collect(batch=2, limit=10)],
            ids,
        )

    def test_empty_scope_and_missing_scope_yield_nothing(self) -> None:
        self.seed([("other", "a.example.com")])
        self.assertEqual(self.collect("example"), [])
        self.assertEqual(self.collect("no-such-scope"), [])

    def test_rejects_non_positive_batch_and_limit(self) -> None:
        for kwargs in ({"batch": 0}, {"batch": -1}, {"limit": 0}, {"limit": -2}):
            with self.subTest(**kwargs), self.assertRaises(ValueError):
                iter_entities(self.engine, "example", **kwargs)

    def test_iter_entities_rejects_invalid_inputs_before_session(self) -> None:
        invalid_calls: list[tuple[object, dict[str, object]]] = [
            ("", {}),
            ("   ", {}),
            (None, {}),
            (123, {}),
            ("example", {"batch": True}),
            ("example", {"batch": False}),
            ("example", {"batch": "2"}),
            ("example", {"batch": 1.5}),
            ("example", {"limit": True}),
            ("example", {"limit": False}),
            ("example", {"limit": "2"}),
            ("example", {"limit": 1.5}),
            ("example", {"status": ""}),
            ("example", {"status": "  "}),
            ("example", {"status": 123}),
            ("example", {"exclude_status": ""}),
            ("example", {"exclude_status": "  "}),
            ("example", {"exclude_status": 123}),
            ("example", {"include_merged": 1}),
            ("example", {"include_merged": "true"}),
            ("example", {"include_merged": None}),
        ]
        with mock.patch("core.entity_store.Session", side_effect=AssertionError("no session")):
            for scope_id, kwargs in invalid_calls:
                with self.subTest(scope_id=scope_id, kwargs=kwargs), self.assertRaises(ValueError):
                    iter_entities(self.engine, scope_id, **kwargs)  # type: ignore[arg-type]

    def test_count_entities_by_status_rejects_invalid_scope_id_before_session(self) -> None:
        with mock.patch("core.entity_store.Session", side_effect=AssertionError("no session")):
            for bad in ("", "   ", None, 123):
                with self.subTest(scope_id=bad), self.assertRaises(ValueError):
                    count_entities_by_status(self.engine, bad)  # type: ignore[arg-type]

    def test_scope_entity_ids_rejects_invalid_scope_id_before_query(self) -> None:
        fake_session = mock.MagicMock(spec=Session)
        fake_session.scalars.side_effect = AssertionError("no query")
        for bad in ("", "   ", None, 123):
            with self.subTest(scope_id=bad), self.assertRaises(ValueError):
                scope_entity_ids(fake_session, bad)  # type: ignore[arg-type]

    def test_count_by_status_is_one_aggregate_query_for_one_scope(self) -> None:  # SC-05
        statuses = ["unscreened", "in_scope", "borderline", "new_status", "borderline"]
        with Session(self.engine) as session, session.begin():
            for scope_id in ("example", "other"):
                for i, status in enumerate(statuses if scope_id == "example" else ["borderline"]):
                    domain = f"h{i}.example.com"
                    session.add(
                        Entity(scope_id=scope_id, name=domain, primary_domain=domain, status=status)
                    )
        statements: list[str] = []
        sa.event.listen(
            self.engine,
            "before_cursor_execute",
            lambda conn, cur, statement, *rest: statements.append(statement),
        )
        counts = count_entities_by_status(self.engine, "example")
        self.assertEqual(
            list(counts.items()),
            [("borderline", 2), ("in_scope", 1), ("new_status", 1), ("unscreened", 1)],
        )
        self.assertEqual(len(statements), 1)
        self.assertIn("GROUP BY", statements[0])
        self.assertEqual(count_entities_by_status(self.engine, "no-such-scope"), {})


class UndecidedLineTest(unittest.TestCase):  # SC-05
    def test_every_status_but_the_decided_ones_in_name_order(self) -> None:
        counts = {"unscreened": 3, "in_scope": 9, "new_status": 1, "out_of_scope": 4}
        self.assertEqual(
            undecided_line(counts, decided={"in_scope", "out_of_scope"}, advice="do this"),
            "skipped 4 undecided entities (new_status: 1, unscreened: 3); do this",
        )

    def test_none_when_everything_is_decided(self) -> None:
        for counts in ({}, {"in_scope": 2, "out_of_scope": 1}):
            with self.subTest(counts=counts):
                self.assertIsNone(
                    undecided_line(counts, decided={"in_scope", "out_of_scope"}, advice="x")
                )

    def test_rejects_invalid_advice_and_counts(self) -> None:
        for bad_advice in (None, 123, ["a"]):
            with self.subTest(advice=bad_advice), self.assertRaises(ValueError):
                undecided_line(
                    {"unscreened": 1},
                    decided={"in_scope"},
                    advice=bad_advice,  # type: ignore[arg-type]
                )
        bad_counts: list[object] = [
            None,
            [("unscreened", 1)],
            {"": 1},
            {"   ": 1},
            {123: 1},
            {"unscreened": -1},
            {"unscreened": True},
            {"unscreened": False},
            {"unscreened": "1"},
            {"unscreened": 1.5},
            {"in_scope": -1},
        ]
        for counts in bad_counts:
            with self.subTest(counts=counts), self.assertRaises(ValueError):
                undecided_line(
                    counts,  # type: ignore[arg-type]
                    decided={"in_scope"},
                    advice="do this",
                )


if __name__ == "__main__":
    unittest.main()
