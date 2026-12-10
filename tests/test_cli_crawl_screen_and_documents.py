"""SO-11: ``landscape crawl`` skips screen-excluded entities and ranks PDF slots by link terms.

Offline fakes only, reused from :mod:`tests.test_cli_crawl_entities` and
:mod:`tests.test_cli_crawl_documents`.
"""

from __future__ import annotations

import unittest

import sqlalchemy as sa
from sqlalchemy.orm import Session
from tests import test_cli_crawl_documents as doc_tests
from tests import test_cli_crawl_entities as entity_tests
from tests.test_cli_crawl_entities import SCOPE_ID

from core.entity_store import Entity, iter_entities
from core.screen_store import STATUS_BORDERLINE, STATUS_IN_SCOPE, STATUS_OUT_OF_SCOPE

A = doc_tests.A


class ScreenVerdictCrawlTest(unittest.TestCase):
    seed = entity_tests.EntityCrawlCliTest.seed
    crawl = entity_tests.EntityCrawlCliTest.crawl

    def setUp(self) -> None:
        entity_tests.EntityCrawlCliTest.setUp(self)  # type: ignore[arg-type]

    def set_status(self, entity_id: int, status: str) -> None:
        engine = sa.create_engine(f"sqlite+pysqlite:///{self.db}")
        try:
            with Session(engine) as session, session.begin():
                session.get_one(Entity, entity_id).status = status
        finally:
            engine.dispose()

    def test_screen_excluded_entity_is_not_crawled(self) -> None:
        out, inside, border, _fresh = self.seed(
            [(SCOPE_ID, f"{n}.example.com") for n in ("out", "in", "border", "fresh")]
        )
        self.set_status(out, STATUS_OUT_OF_SCOPE)
        self.set_status(inside, STATUS_IN_SCOPE)
        self.set_status(border, STATUS_BORDERLINE)
        result = self.crawl("--limit", "2")
        self.assertEqual(result.exit_code, 0, result.output)
        # The limit counts crawled entities: the excluded one takes no slot.
        self.assertEqual(
            self.state.scrapes, ["https://in.example.com/", "https://border.example.com/"]
        )
        result = self.crawl()
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertNotIn("https://out.example.com/", self.state.scrapes)
        self.assertIn("https://fresh.example.com/", self.state.scrapes)

    def test_crawl_log_shows_pages_per_screen_status(self) -> None:
        """CR-350: one summary line counts pages written per entity status, sorted."""
        out, inside, border, _fresh, inside2 = self.seed(
            [(SCOPE_ID, f"{n}.example.com") for n in ("out", "in", "border", "fresh", "in2")]
        )
        self.set_status(out, STATUS_OUT_OF_SCOPE)
        self.set_status(inside, STATUS_IN_SCOPE)
        self.set_status(inside2, STATUS_IN_SCOPE)
        self.set_status(border, STATUS_BORDERLINE)
        result = self.crawl()
        self.assertEqual(result.exit_code, 0, result.output)
        lines = [ln for ln in result.output.splitlines() if ln.startswith("pages by status:")]
        self.assertEqual(lines, ["pages by status: borderline 1, in_scope 2, unscreened 1"])
        self.assertNotIn("out_of_scope", result.output)

    def test_iter_entities_exclude_status_pages(self) -> None:
        ids = self.seed([(SCOPE_ID, f"{n}.example.com") for n in "abcde"])
        self.set_status(ids[1], STATUS_OUT_OF_SCOPE)
        self.set_status(ids[2], STATUS_OUT_OF_SCOPE)
        engine = sa.create_engine(f"sqlite+pysqlite:///{self.db}")
        try:
            got = [
                e.id
                for e in iter_entities(
                    engine, SCOPE_ID, batch=1, limit=2, exclude_status=STATUS_OUT_OF_SCOPE
                )
            ]
        finally:
            engine.dispose()
        self.assertEqual(got, [ids[0], ids[3]])


def _labelled(*pairs: tuple[str, str]) -> str:
    body = "".join(f'<a href="{h}">{t}</a>' for h, t in pairs)
    return f"<html><body>{body}</body></html>"


class RankedDocumentSlotTest(unittest.TestCase):
    seed = doc_tests.DocumentCrawlTest.seed
    crawl = doc_tests.DocumentCrawlTest.crawl
    scope_with_crawl = doc_tests.DocumentCrawlTest.scope_with_crawl
    run_crawl = doc_tests.DocumentCrawlTest.run_crawl

    def setUp(self) -> None:
        doc_tests.DocumentCrawlTest.setUp(self)  # type: ignore[arg-type]

    def test_term_matching_pdf_later_on_the_page_wins_a_slot(self) -> None:
        self.seed([(SCOPE_ID, "a.example.com")])
        self.state.pages[f"{A}/"] = _labelled(
            ("/menu.pdf", "Menu"),
            ("/flyer.pdf", "Flyer"),
            ("/x1.pdf", "Annual report"),
            ("/reports/x2.pdf", "Download"),
        )
        result = self.run_crawl(
            "crawl: {max_documents: 2, priority_links: [annual report, reports]}"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.docs.fetched, [f"{A}/x1.pdf", f"{A}/reports/x2.pdf"])

    def test_ranked_first_then_unranked_each_in_page_order(self) -> None:
        self.seed([(SCOPE_ID, "a.example.com")])
        self.state.pages[f"{A}/"] = _labelled(
            ("/a.pdf", "A"), ("/b.pdf", "B"), ("/r.pdf", "Annual report"), ("/c.pdf", "C")
        )
        result = self.run_crawl("crawl: {max_documents: 3, priority_links: [annual report]}")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.docs.fetched, [f"{A}/r.pdf", f"{A}/a.pdf", f"{A}/b.pdf"])

    def test_ties_keep_page_order(self) -> None:
        self.seed([(SCOPE_ID, "a.example.com")])
        self.state.pages[f"{A}/"] = _labelled(
            ("/r1.pdf", "Annual report"), ("/r2.pdf", "Annual report"), ("/r3.pdf", "Annual report")
        )
        result = self.run_crawl("crawl: {max_documents: 2, priority_links: [annual report]}")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.docs.fetched, [f"{A}/r1.pdf", f"{A}/r2.pdf"])

    def test_ranked_pdf_on_a_later_page_wins_a_slot(self) -> None:
        self.seed([(SCOPE_ID, "a.example.com")])
        self.state.pages[f"{A}/"] = _labelled(("/a.pdf", "A"), ("/p", "page"))
        self.state.pages[f"{A}/p"] = _labelled(("/r.pdf", "Annual report"))
        result = self.run_crawl(
            "crawl: {max_pages: 2, max_documents: 1, discover_links: true, "
            "priority_links: [annual report]}"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.docs.fetched, [f"{A}/r.pdf"])
