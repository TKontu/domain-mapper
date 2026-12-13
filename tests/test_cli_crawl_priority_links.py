"""Tests for ``crawl.priority_links`` in ``landscape crawl`` (SO-05); offline fakes only."""

from __future__ import annotations

import json
import os
import unittest

import sqlalchemy as sa
from sqlalchemy.orm import Session
from tests import test_cli_crawl_entities as entity_tests
from tests.test_cli_crawl_entities import SCOPE_ID

from core.runs import WorkUnit

SITE = "https://alpha.example.com"
Link = str | tuple[str, str]  # href, or (href, inner HTML of the anchor)


class PriorityLinksCrawlTest(unittest.TestCase):
    """Budget for discovered links = ``max_pages`` - 1 here (homepage), half rounded down ranked."""

    seed = entity_tests.EntityCrawlCliTest.seed
    crawl = entity_tests.EntityCrawlCliTest.crawl
    scope_with_crawl = entity_tests.EntityCrawlCliTest.scope_with_crawl

    def setUp(self) -> None:
        entity_tests.EntityCrawlCliTest.setUp(self)  # type: ignore[arg-type]

    def fetched(
        self,
        pages: dict[str, list[Link]],
        max_pages: int,
        terms: list[str] | None = None,
        **policy: object,
    ) -> list[str]:
        """Crawl one entity whose ``pages`` map path -> links; return the paths fetched."""
        self.seed([(SCOPE_ID, "alpha.example.com")])
        for path, links in pages.items():
            pairs = [(link, "x") if isinstance(link, str) else link for link in links]
            body = "".join(f'<a href="{href}">{text}</a>' for href, text in pairs)
            # A title of its own: an equal page would be a repeat (CRAWL-711).
            head = f"<head><title>{path}</title></head>"
            self.state.pages[SITE + path] = f"<html>{head}<body><p>Text.</p>{body}</body></html>"
        crawl = {"max_pages": max_pages, "discover_links": True, **policy}
        if terms is not None:
            crawl["priority_links"] = terms
        self.result = self.crawl(scope=self.scope_with_crawl("crawl: " + json.dumps(crawl)))
        return [url.removeprefix(SITE) for url in self.state.scrapes]

    def unit_hashes(self) -> list[str]:
        engine = sa.create_engine(f"sqlite+pysqlite:///{self.db}")
        try:
            with Session(engine) as session:
                return list(session.scalars(sa.select(WorkUnit.input_hash)))
        finally:
            engine.dispose()

    # --- option empty: values below were computed with the code of commit 88a4195 ---

    OFF_PAGES: dict[str, list[Link]] = {
        "/": ["/login", "/b", "/en", ("/c", "Prices")],
        "/b": ["/price", "/d"],
    }
    OFF_ORDER = ["/", "/a", "/b", "/c"]
    OFF_HASH = "bc73e39f8bf89078b9cad57116945d4a17661a1018557153ce0d5080b5ae5eb0"
    OFF_HASH_DOCUMENTS = "62c2fb80935cdce275e792b955fd46cf1128b86b50b16d72e57cec2f90bb1836"

    def test_absent_option_keeps_order_and_unit_hash(self) -> None:
        self.assertEqual(self.fetched(self.OFF_PAGES, 4, priority_paths=["/a"]), self.OFF_ORDER)
        self.assertEqual(self.unit_hashes(), [self.OFF_HASH])

    def test_empty_option_keeps_order_and_unit_hash(self) -> None:
        self.assertEqual(self.fetched(self.OFF_PAGES, 4, [], priority_paths=["/a"]), self.OFF_ORDER)
        self.assertEqual(self.unit_hashes(), [self.OFF_HASH])

    def test_empty_option_keeps_the_unit_hash_with_documents_on(self) -> None:
        os.environ["MINERU_URL"] = self.base  # never called (no PDF links); setUp restores it
        self.fetched(self.OFF_PAGES, 4, priority_paths=["/a"], max_documents=2)
        self.assertEqual(self.unit_hashes(), [self.OFF_HASH_DOCUMENTS])

    def test_set_option_changes_the_unit_hash(self) -> None:
        self.fetched(self.OFF_PAGES, 4, ["price"], priority_paths=["/a"])
        self.assertEqual(len(self.unit_hashes()), 1)
        self.assertNotEqual(self.unit_hashes(), [self.OFF_HASH])

    # --- what matches ---

    def test_match_by_path_is_fetched_first(self) -> None:
        self.assertEqual(
            self.fetched({"/": ["/a", "/b", "/our-price.html"]}, 3, ["price"]),
            ["/", "/our-price.html", "/a"],
        )

    def test_match_by_anchor_text_only(self) -> None:
        home: list[Link] = ["/a", "/b", ("/x9", "<span>Our</span><b>Price</b><i>List</i>")]
        self.assertEqual(self.fetched({"/": home}, 3, ["price list"]), ["/", "/x9", "/a"])

    def test_accents_and_case_are_folded_in_terms_paths_and_text(self) -> None:
        home: list[Link] = ["/a", "/b", "/c", "/Qualit%C3%A9", ("/x9", "PR&Eacute;CIS")]
        self.assertEqual(
            self.fetched({"/": home}, 5, ["qualite", "précis"]),
            ["/", "/Qualit%C3%A9", "/x9", "/a", "/b"],
        )

    # --- order and share ---

    def test_match_on_a_later_page_beats_an_earlier_unfetched_link(self) -> None:
        pages: dict[str, list[Link]] = {"/": ["/a", "/b", "/c"], "/a": ["/d", "/price"]}
        self.assertEqual(self.fetched(pages, 4, ["price"]), ["/", "/a", "/price", "/b"])

    def test_later_page_can_turn_a_waiting_link_into_a_match(self) -> None:
        pages: dict[str, list[Link]] = {"/": ["/a", "/b", "/x"], "/a": [("/x/", "Price")]}
        self.assertEqual(self.fetched(pages, 4, ["price"]), ["/", "/a", "/x", "/b"])

    def test_unranked_links_keep_half_of_an_even_budget(self) -> None:
        home: list[Link] = ["/price/1", "/price/2", "/price/3", "/a", "/b", "/c"]
        self.assertEqual(
            self.fetched({"/": home}, 5, ["price"]), ["/", "/price/1", "/price/2", "/a", "/b"]
        )

    def test_unranked_links_get_the_odd_page(self) -> None:
        home: list[Link] = ["/price/1", "/price/2", "/a", "/b", "/c"]
        self.assertEqual(self.fetched({"/": home}, 4, ["price"]), ["/", "/price/1", "/a", "/b"])

    def test_share_unused_by_unranked_links_goes_to_matches(self) -> None:
        home: list[Link] = [*(f"/price/{i}" for i in range(1, 6)), "/a", "/login"]
        self.assertEqual(
            self.fetched({"/": home}, 6, ["price"]),
            ["/", "/price/1", "/price/2", "/a", "/price/3", "/price/4"],
        )

    def test_share_unused_by_matches_goes_to_unranked_links(self) -> None:
        home: list[Link] = ["/a", "/b", "/c", "/d", "/price"]
        self.assertEqual(self.fetched({"/": home}, 5, ["price"]), ["/", "/price", "/a", "/b", "/c"])

    def test_budget_of_one_goes_to_an_unranked_link(self) -> None:
        self.assertEqual(self.fetched({"/": ["/price", "/a"]}, 2, ["price"]), ["/", "/a"])

    def test_budget_of_one_without_an_unranked_link_goes_to_a_match(self) -> None:
        self.assertEqual(self.fetched({"/": ["/en", "/price"]}, 2, ["price"]), ["/", "/price"])

    def test_priority_paths_are_outside_the_share(self) -> None:
        self.assertEqual(
            self.fetched(
                {"/": ["/price/1", "/price/2", "/a", "/b"]},
                4,
                ["price"],
                priority_paths=["/price/0"],
            ),
            ["/", "/price/0", "/price/1", "/a"],
        )

    def test_matching_postponed_links_stay_postponed(self) -> None:
        home: list[Link] = ["/privacy-price", ("/en", "Price"), "/a", "/price"]
        self.assertEqual(
            self.fetched({"/": home}, 10, ["price"]), ["/", "/price", "/a", "/en", "/privacy-price"]
        )

    # --- accounting ---

    def test_failures_count_and_no_url_is_attempted_twice(self) -> None:
        self.state.broken.add(f"{SITE}/price/1")
        self.state.statuses[f"{SITE}/a"] = 404
        links: list[Link] = [
            "/", "/a", "/a/", ("/a", "Price"), "/price/1", "/price/1/", "/b", "/price/2", "/c",
            "/price/3", "/d",
        ]  # fmt: skip
        pages = {path: links for path in ("/", "/a", "/b", "/price/2")}
        # "/a" matches by the text of its third anchor.
        self.assertEqual(
            self.fetched(pages, 6, ["price"]), ["/", "/a", "/price/1", "/b", "/c", "/d"]
        )
        self.assertEqual(self.result.exit_code, 1, self.result.output)

    def test_every_budget_is_kept_and_filled(self) -> None:
        links: list[Link] = [f"/price/{i}" for i in range(9)] + [f"/p{i}" for i in range(9)]
        links += [(f"/p{i}", "Price") for i in range(0, 9, 2)]
        for max_pages in range(1, 14):
            with self.subTest(max_pages=max_pages):
                self.state.scrapes.clear()
                self.setUp()
                got = self.fetched(
                    {"/": links, "/p1": links, "/price/0": links}, max_pages, ["price"]
                )
                self.assertEqual(len(got), max_pages)
                self.assertEqual(len(set(got)), max_pages)

    def test_many_waiting_links_becoming_matches_leave_the_unranked_share(self) -> None:
        # The first 4 waiting links all become matches on "/a"; later unranked links must remain.
        early = [f"/e{i}" for i in range(4)]
        pages: dict[str, list[Link]] = {
            "/": [*early, "/u1", "/u2", "/u3"],
            "/e0": [(path, "Price") for path in early],
        }
        self.assertEqual(self.fetched(pages, 5, ["price"]), ["/", "/e0", "/e1", "/e2", "/u1"])

    def test_without_discovery_the_option_fetches_nothing_more(self) -> None:
        self.assertEqual(self.fetched({"/": ["/price"]}, 5, ["price"], discover_links=False), ["/"])


if __name__ == "__main__":
    unittest.main()
