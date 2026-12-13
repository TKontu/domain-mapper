"""Repeated pages in ``landscape crawl`` (CRAWL-711); offline fakes only."""

from __future__ import annotations

import json
import unittest

import sqlalchemy as sa
from sqlalchemy.orm import Session
from tests import test_cli_crawl_documents as document_tests
from tests import test_cli_crawl_entities as entity_tests
from tests.test_cli_crawl_entities import SCOPE_ID

from core.page_repeats import MAX_REPEATS_IN_A_ROW
from core.runs import WorkUnit
from core.snapshot_store import SnapshotRow, latest_snapshot_ids

SITE = "https://alpha.example.com"


def page(text: str, *links: str, title: str = "T", token: str = "") -> str:
    """One page; ``token`` changes its bytes but not its text."""
    anchors = "".join(f'<a href="{link}"></a>' for link in links)
    head = f'<title>{title}</title><meta name="t" content="{token}">'
    return f"<html><head>{head}</head><body><p>{text}</p>{anchors}</body></html>"


class RepeatCrawlTest(unittest.TestCase):
    seed = entity_tests.EntityCrawlCliTest.seed
    crawl = entity_tests.EntityCrawlCliTest.crawl
    scope_with_crawl = entity_tests.EntityCrawlCliTest.scope_with_crawl
    snapshot_rows = entity_tests.EntityCrawlCliTest.snapshot_rows

    def setUp(self) -> None:
        entity_tests.EntityCrawlCliTest.setUp(self)  # type: ignore[arg-type]
        self.entity = self.seed([(SCOPE_ID, "alpha.example.com")])[0]

    def run_site(self, pages: dict[str, str], max_pages: int, **policy: object) -> None:
        self.state.pages.update({SITE + path: html for path, html in pages.items()})
        self.state.scrapes.clear()
        body = {"max_pages": max_pages, "discover_links": True, **policy}
        self.result = self.crawl(scope=self.scope_with_crawl("crawl: " + json.dumps(body)))
        self.assertEqual(self.result.exit_code, 0, self.result.output)

    def fetched(self) -> list[str]:
        return [url.removeprefix(SITE) for url in self.state.scrapes]

    def stored(self) -> list[str]:
        return [row.url.removeprefix(SITE) for row in self.snapshot_rows()]

    def summary(self) -> list[str]:
        return [x for x in self.result.stdout.splitlines() if x.startswith("repeated pages ")]

    # --- detection ---

    def test_addresses_that_redirect_to_the_start_page_free_their_slots(self) -> None:
        links = ("/a", "/b", "/c", "/d")
        pages = {"/": page("Start", *links, token="0")}
        for n, path in enumerate(("/a", "/b"), 1):  # the start page with another text each time
            pages[path] = page(f"Start, visitor {n}", *links)
            self.state.final_urls[SITE + path] = SITE + "/"
        self.run_site(pages, 3)
        self.assertEqual(self.fetched(), ["/", "/a", "/b", "/c", "/d"])
        self.assertEqual(self.stored(), ["/", "/c", "/d"])
        self.assertIn(f"skipped {SITE}/a repeat of {SITE}/", self.result.stdout)
        self.assertEqual(
            self.summary(), [f"repeated pages entity={self.entity} count=2 not stored=2"]
        )

    def test_same_text_at_other_addresses_without_a_redirect_frees_the_slots(self) -> None:
        links = ("/a", "/b", "/c", "/d")
        pages = {p: page("Start", *links, token=p) for p in ("/", "/a", "/b")}
        self.run_site(pages, 3)
        self.assertEqual(self.fetched(), ["/", "/a", "/b", "/c", "/d"])
        self.assertEqual(self.stored(), ["/", "/c", "/d"])

    def test_same_bytes_without_any_text_are_a_repeat(self) -> None:
        pages = {"/": page("Start", "/a", "/b", "/c"), "/a": page(""), "/b": page("")}
        self.run_site(pages, 3)
        self.assertEqual(self.stored(), ["/", "/a", "/c"])

    def test_pages_without_text_are_not_compared_by_text(self) -> None:
        pages = {"/": page("Start", "/a", "/b", "/c")}
        pages |= {"/a": page("", token="1"), "/b": page("", token="2")}
        self.run_site(pages, 3)
        self.assertEqual(self.stored(), ["/", "/a", "/b"])
        self.assertEqual(self.summary(), [])

    def test_two_different_short_pages_are_both_kept(self) -> None:
        pages = {"/": page("Start", "/a", "/b", "/c"), "/a": page("Yes."), "/b": page("No.")}
        self.run_site(pages, 3)
        self.assertEqual(self.fetched(), ["/", "/a", "/b"])
        self.assertEqual(self.stored(), ["/", "/a", "/b"])
        self.assertEqual(self.summary(), [])

    def test_same_text_under_another_title_is_kept(self) -> None:
        pages = {"/": page("Start", "/a", "/b", "/c")}
        pages |= {"/a": page("Loading", title="A"), "/b": page("Loading", title="B")}
        self.run_site(pages, 3)
        self.assertEqual(self.stored(), ["/", "/a", "/b"])

    def test_redirects_that_differ_in_the_query_are_not_the_same_address(self) -> None:
        for n, path in enumerate(("/a", "/b")):
            self.state.final_urls[SITE + path] = f"{SITE}/show?id={n}"
        self.run_site({"/": page("Start", "/a", "/b", "/c")}, 3)
        self.assertEqual(self.stored(), ["/", "/a", "/b"])

    def test_the_same_page_of_two_entities_is_stored_for_both(self) -> None:
        self.seed([(SCOPE_ID, "beta.example.com")])
        self.state.pages["https://beta.example.com/"] = page("Start")
        self.run_site({"/": page("Start")}, 2)
        self.assertEqual(len(self.snapshot_rows()), 2)

    # --- order ---

    def test_normal_site_keeps_its_pages_and_their_order(self) -> None:
        pages = {
            "/": page("Start", "/login", "/b", "/en", "/c"),
            "/a": page("A", "/e"),
            "/b": page("B", "/price", "/d"),
        }
        self.run_site(pages, 5, priority_paths=["/a"], priority_links=["price"])
        # Computed with the code of commit 0ebe62d.
        self.assertEqual(self.fetched(), ["/", "/a", "/b", "/price", "/c"])
        self.assertEqual(self.stored(), self.fetched())

    def test_freed_slots_go_to_priority_paths_beyond_the_limit_first(self) -> None:
        pages = {"/": page("Start", "/x"), "/a": page("Start", "/x")}
        self.run_site(pages, 3, priority_paths=["/a", "/b", "/c"])
        self.assertEqual(self.fetched(), ["/", "/a", "/b", "/c"])

    def test_freed_slots_reach_priority_paths_without_link_discovery(self) -> None:
        pages = {"/": page("Start"), "/a": page("Start")}
        self.run_site(pages, 2, priority_paths=["/a", "/b"], discover_links=False)
        self.assertEqual(self.fetched(), ["/", "/a", "/b"])

    def test_links_of_a_start_page_fetched_under_a_full_budget_are_used(self) -> None:
        pages = {"/": page("Start", "/x"), "/a": page("Start"), "/x": page("X")}
        self.state.final_urls[SITE + "/a"] = SITE + "/"
        self.run_site(pages, 2, priority_paths=["/a"])
        self.assertEqual(self.stored(), ["/", "/x"])

    def test_links_found_only_on_a_repeat_are_followed(self) -> None:
        pages = {"/": page("Start", "/en/about"), "/en/about": page("Start", "/en/new")}
        pages = {p: h.replace("<a", "<nav><a", 1) + "</nav>" for p, h in pages.items()}
        self.run_site(pages, 3)
        self.assertEqual(self.stored(), ["/", "/en/new"])

    def test_a_repeated_ranked_link_gives_its_share_back(self) -> None:
        links = ("/u1", "/u2", "/u3", "/price-1", "/price-2", "/price-3")
        pages = {"/": page("Start", *links), "/price-1": page("Start", *links)}
        self.run_site(pages, 5, priority_links=["price"])
        self.assertEqual(self.fetched(), ["/", "/price-1", "/price-2", "/price-3", "/u1", "/u2"])

    # --- bound ---

    def endless(self, count: int = 200) -> dict[str, str]:
        links = [f"/p{n}" for n in range(count)]
        return {p: page("Start", *links, token=p) for p in ("/", *links)}

    def test_a_crawl_past_its_limit_stops_after_repeats_in_a_row(self) -> None:
        pages = self.endless()
        pages |= {f"/p{n}": page(f"New {n}") for n in range(14)}
        self.run_site(pages, 20)
        self.assertEqual(len(self.stored()), 15)
        self.assertEqual(len(self.fetched()), 15 + MAX_REPEATS_IN_A_ROW)
        self.assertIn("stopped: too many repeats", self.summary()[0])

    def test_a_site_of_one_page_stops_at_as_many_repeats_as_the_page_limit(self) -> None:
        self.run_site(self.endless(), 4)
        self.assertEqual(len(self.fetched()), 1 + 4)
        self.assertEqual(self.stored(), ["/"])

    def test_a_site_of_one_page_gets_no_more_requests_than_the_page_limit(self) -> None:
        self.run_site(self.endless(), 30)
        self.assertEqual(len(self.fetched()), 30)
        self.assertEqual(self.stored(), ["/"])

    def test_scattered_repeats_stop_at_twice_the_page_limit(self) -> None:
        pages = self.endless()
        for n in range(0, 200, 5):  # one page in five is new
            pages[f"/p{n}"] = page(f"New {n}")
        self.run_site(pages, 20)
        self.assertEqual(len(self.fetched()) - len(self.stored()), 20)
        self.assertLessEqual(len(self.fetched()), 40)

    # --- storage ---

    def test_an_address_stored_by_an_earlier_crawl_is_stored_again(self) -> None:
        links = ("/a", "/b", "/c")
        self.run_site({"/": page("Start", *links), "/a": page("Old offer")}, 2)
        self.assertEqual(self.stored(), ["/", "/a"])
        pages = {p: page("Start", *links, token=p) for p in ("/", "/a", "/b")}
        self.run_site(pages, 3)  # another policy, so another unit: the entity is crawled again
        self.assertEqual(self.fetched(), ["/", "/a", "/b", "/c"])
        self.assertEqual(self.stored()[2:], ["/", "/a", "/c"])
        self.assertEqual(
            self.summary(), [f"repeated pages entity={self.entity} count=2 not stored=1"]
        )
        engine = sa.create_engine(f"sqlite+pysqlite:///{self.db}")
        self.addCleanup(engine.dispose)
        with Session(engine) as session:
            current = set(session.scalars(latest_snapshot_ids(self.entity)))
            old = session.scalars(sa.select(SnapshotRow.id).where(SnapshotRow.url == SITE + "/a"))
            self.assertNotIn(min(old), current)  # the old offer is no longer read

    def test_a_redirect_to_a_page_of_this_crawl_is_not_stored_in_a_later_crawl(self) -> None:
        pages = {p: page("Start", "/a", "/b") for p in ("/", "/a")}
        self.state.final_urls[SITE + "/a"] = SITE + "/"
        self.run_site(pages, 2)
        self.run_site(pages, 3)
        self.assertEqual(self.stored(), ["/", "/b", "/", "/b"])

    def test_a_unit_finished_before_this_change_is_not_crawled_again(self) -> None:
        pages = {"/": page("Start", "/a"), "/a": page("Start", "/a")}
        self.run_site(pages, 4, priority_paths=["/a"])
        engine = sa.create_engine(f"sqlite+pysqlite:///{self.db}")
        self.addCleanup(engine.dispose)
        with Session(engine) as session:
            hashes = list(session.scalars(sa.select(WorkUnit.input_hash)))
        # Computed with the code of commit 88a4195 (test_cli_crawl_priority_links.OFF_HASH).
        self.assertEqual(
            hashes, ["bc73e39f8bf89078b9cad57116945d4a17661a1018557153ce0d5080b5ae5eb0"]
        )
        self.run_site(pages, 4, priority_paths=["/a"])
        self.assertEqual(self.fetched(), [])


class RepeatedDocumentTest(unittest.TestCase):
    """PDF links keep their own budget, also when every PDF is the same."""

    seed = document_tests.DocumentCrawlTest.seed
    crawl = document_tests.DocumentCrawlTest.crawl
    scope_with_crawl = document_tests.DocumentCrawlTest.scope_with_crawl
    run_crawl = document_tests.DocumentCrawlTest.run_crawl
    rows = document_tests.DocumentCrawlTest.rows

    def setUp(self) -> None:
        document_tests.DocumentCrawlTest.setUp(self)  # type: ignore[arg-type]

    def test_equal_pdfs_are_all_stored_and_links_on_repeats_count(self) -> None:
        a = document_tests.A
        self.seed([(SCOPE_ID, "a.example.com")])
        self.docs.same_body = True
        self.state.pages[f"{a}/"] = page("Start", "/x", "/1.pdf")
        self.state.pages[f"{a}/x"] = page("Start", "/x", "/2.pdf").replace("<a", "<nav><a", 1)
        result = self.run_crawl(
            "crawl:\n  max_pages: 3\n  discover_links: true\n  max_documents: 5\n"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.docs.fetched, [f"{a}/1.pdf", f"{a}/2.pdf"])
        self.assertEqual(len(self.rows()[0]), 2)
        self.assertIn("count=1 not stored=1", result.stdout)
