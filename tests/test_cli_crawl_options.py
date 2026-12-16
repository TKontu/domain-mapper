"""Tests for ``--homepage-only`` and ``--status`` on ``landscape crawl`` (CR-762); offline fakes."""

from __future__ import annotations

import os
import unittest
from unittest import mock

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app import cli
from core.entity_store import STATUS_UNSCREENED, Entity
from core.runs import create_all
from core.screen_store import (
    STATUS_BORDERLINE,
    STATUS_IN_SCOPE,
    STATUS_INSUFFICIENT_TEXT,
    STATUS_OUT_OF_SCOPE,
)
from tests import test_cli_crawl_entities as entity_tests
from tests.test_cli_crawl_entities import SCOPE_ID


class CrawlOptionsCliTest(unittest.TestCase):
    seed = entity_tests.EntityCrawlCliTest.seed
    crawl = entity_tests.EntityCrawlCliTest.crawl
    scope_with_crawl = entity_tests.EntityCrawlCliTest.scope_with_crawl
    snapshots = entity_tests.EntityCrawlCliTest.snapshots

    def setUp(self) -> None:
        entity_tests.EntityCrawlCliTest.setUp(self)  # type: ignore[arg-type]

    def _seed_with_status(self, rows: list[tuple[str, str]]) -> list[int]:
        """Insert ``(primary_domain, status)`` entities in order; return their ids."""
        engine = sa.create_engine(f"sqlite+pysqlite:///{self.db}")
        ids: list[int] = []
        try:
            create_all(engine)
            with Session(engine) as session, session.begin():
                for domain, status in rows:
                    entity = Entity(
                        scope_id=SCOPE_ID,
                        name=domain,
                        primary_domain=domain,
                        status=status,
                    )
                    session.add(entity)
                    session.flush()
                    ids.append(entity.id)
        finally:
            engine.dispose()
        return ids

    def test_homepage_only_with_url_exits_2_before_db_or_network(self) -> None:
        with mock.patch.object(cli, "_open_engine", side_effect=AssertionError("DB opened")):
            res = self.crawl("--url", "https://a.example.com/", "--homepage-only")
        self.assertEqual(res.exit_code, 2, res.output)
        self.assertIn("--homepage-only", res.stderr)
        self.assertIn("--url", res.stderr)
        self.assertEqual(self.state.scrapes, [])
        self.assertFalse(self.db.exists())

    def test_status_with_url_exits_2_before_db_or_network(self) -> None:
        with mock.patch.object(cli, "_open_engine", side_effect=AssertionError("DB opened")):
            res = self.crawl("--url", "https://a.example.com/", "--status", STATUS_UNSCREENED)
        self.assertEqual(res.exit_code, 2, res.output)
        self.assertIn("--status", res.stderr)
        self.assertIn("--url", res.stderr)
        self.assertEqual(self.state.scrapes, [])
        self.assertFalse(self.db.exists())

    def test_invalid_status_exits_2_before_db_or_network(self) -> None:
        for bad in ("bogus", "merged"):
            with (
                self.subTest(status=bad),
                mock.patch.object(cli, "_open_engine", side_effect=AssertionError("DB opened")),
            ):
                res = self.crawl("--status", bad)
                self.assertEqual(res.exit_code, 2, res.output)
                self.assertIn(bad, res.stderr)
                for valid in (
                    STATUS_UNSCREENED,
                    STATUS_IN_SCOPE,
                    STATUS_OUT_OF_SCOPE,
                    STATUS_BORDERLINE,
                    STATUS_INSUFFICIENT_TEXT,
                ):
                    self.assertIn(valid, res.stderr)
                self.assertEqual(self.state.scrapes, [])
                self.assertFalse(self.db.exists())

    def test_homepage_only_ignores_policy_and_does_not_require_mineru(self) -> None:
        scope = self.scope_with_crawl(
            "crawl:\n"
            "  max_pages: 5\n"
            "  discover_links: true\n"
            "  max_documents: 3\n"
            "  priority_paths:\n"
            "    - /about\n"
            "    - /products\n"
        )
        self.seed([(SCOPE_ID, "a.example.com")])
        self.state.pages["https://a.example.com/"] = (
            "<html><head><title>Home</title></head><body>"
            '<a href="/discovered">Discovered</a>'
            '<a href="/brochure.pdf">PDF</a>'
            "</body></html>"
        )
        # Ensure MINERU_URL is absent so full policy would fail with exit 2.
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MINERU_URL", None)
            res = self.crawl("--homepage-only", scope=scope)
        self.assertEqual(res.exit_code, 0, res.output)
        self.assertEqual(self.state.scrapes, ["https://a.example.com/"])
        self.assertEqual(len(self.snapshots()), 1)

    def test_homepage_only_then_full_crawl_recrawls_with_full_policy(self) -> None:
        scope = self.scope_with_crawl(
            "crawl:\n  max_pages: 3\n  discover_links: true\n  priority_paths:\n    - /about\n"
        )
        self.seed([(SCOPE_ID, "a.example.com")])
        self.state.pages["https://a.example.com/"] = (
            '<html><head><title>Home</title></head><body><a href="/extra">Extra</a></body></html>'
        )

        first = self.crawl("--homepage-only", scope=scope)
        self.assertEqual(first.exit_code, 0, first.output)
        self.assertEqual(self.state.scrapes, ["https://a.example.com/"])

        self.state.scrapes.clear()
        second = self.crawl(scope=scope)
        self.assertEqual(second.exit_code, 0, second.output)
        self.assertNotIn("skipped 1", second.stdout)
        self.assertEqual(
            self.state.scrapes,
            [
                "https://a.example.com/",
                "https://a.example.com/about",
                "https://a.example.com/extra",
            ],
        )

    def test_status_filters_entities_and_default_excludes_out_of_scope(self) -> None:
        self._seed_with_status(
            [
                ("unscreened.example.com", STATUS_UNSCREENED),
                ("inscope.example.com", STATUS_IN_SCOPE),
                ("borderline.example.com", STATUS_BORDERLINE),
                ("out.example.com", STATUS_OUT_OF_SCOPE),
            ]
        )

        # --status unscreened: only unscreened entity is crawled.
        res_unscreened = self.crawl("--status", STATUS_UNSCREENED)
        self.assertEqual(res_unscreened.exit_code, 0, res_unscreened.output)
        self.assertEqual(self.state.scrapes, ["https://unscreened.example.com/"])

        # --status out_of_scope: crawls out_of_scope entity (not excluded).
        self.state.scrapes.clear()
        res_out = self.crawl("--status", STATUS_OUT_OF_SCOPE)
        self.assertEqual(res_out.exit_code, 0, res_out.output)
        self.assertEqual(self.state.scrapes, ["https://out.example.com/"])

        # Default (omitting --status): excludes out_of_scope, crawls remaining un-crawled entities
        # (unscreened was already done under StageRunner, so inscope & borderline are newly crawled).
        self.state.scrapes.clear()
        res_default = self.crawl()
        self.assertEqual(res_default.exit_code, 0, res_default.output)
        self.assertEqual(
            self.state.scrapes,
            [
                "https://inscope.example.com/",
                "https://borderline.example.com/",
            ],
        )


if __name__ == "__main__":
    unittest.main()
