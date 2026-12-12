"""DOSSIER-1: sitemap parsing, ranking, cleaning, dedupe, cost and the dossier-sources CLI step."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

import sqlalchemy as sa

from app import cli, dossier_sources
from app.dossier_sources import LiveWeb, Page
from core.dossier import (
    DossierPrice,
    EntityDeduper,
    clean_text,
    dossier_cost_usd,
    estimate_tokens,
    parse_sitemap,
    rank_sitemap_urls,
    url_key,
)
from core.links import fold_link_term

EXAMPLE_SCOPE = Path(__file__).resolve().parent.parent / "scopes" / "_example"
PRICE = DossierPrice("model-x", 0.5, 2.0, "test")
PROSE = "Avalor agency translates regulated documents for courts and notaries every day."


class SitemapTest(unittest.TestCase):
    def test_urlset_and_index(self) -> None:
        body = (
            b'<?xml version="1.0"?><urlset><url><loc> https://a.test/x?p=1&amp;q=2 </loc></url>'
            b"<url><loc><![CDATA[https://a.test/y]]></loc></url><url><loc>mailto:z</loc></url>"
            b"</urlset>"
        )
        found = parse_sitemap(body)
        self.assertEqual(found.urls, ("https://a.test/x?p=1&q=2", "https://a.test/y"))
        index = parse_sitemap(b"<sitemapindex><sitemap><loc>https://a.test/s1.xml</loc>")
        self.assertEqual((index.urls, index.children), ((), ("https://a.test/s1.xml",)))

    def test_rank_puts_terms_first_and_drops_seen_offhost_deferred(self) -> None:
        terms = (fold_link_term("price list") or "",)
        urls = [
            "https://a.test/about",
            "https://www.a.test/price-list.pdf",
            "https://other.test/price-list",
            "https://a.test/login",
            "https://a.test/stored/",
            "https://a.test/about",
        ]
        ranked = rank_sitemap_urls(
            urls,
            hosts=("a.test", "www.a.test"),
            link_terms=terms,
            exclude={url_key("http://a.test/stored")},
            cap=5,
        )
        self.assertEqual(ranked, ["https://www.a.test/price-list.pdf", "https://a.test/about"])
        self.assertEqual(
            rank_sitemap_urls(urls, hosts=("a.test",), link_terms=terms, exclude=set(), cap=0), []
        )


class CleanDedupeTest(unittest.TestCase):
    def test_clean_removes_empty_images_and_skip_links(self) -> None:
        raw = "[Skip to content](#main)\n![](https://a.test/logo.png)\n\n" + PROSE
        self.assertEqual(clean_text(raw), PROSE)

    def test_dedupe_exact_near_repeated_blocks(self) -> None:
        footer = "Copyright Avalor agency all rights reserved and contact details here."
        d = EntityDeduper()
        first, reason = d.admit(PROSE + "\n\n" + footer)
        self.assertIsNone(reason)
        self.assertIn(footer, first)
        self.assertEqual(d.admit(PROSE + "\n\n" + footer)[1], "exact")
        other = "Brennmark office opened a new legal team for certified patent work in 2024."
        kept, reason = d.admit(other + "\n\n" + footer)
        self.assertIsNone(reason)
        self.assertEqual(kept, other)  # repeated footer dropped
        self.assertEqual(d.admit(footer)[1], "repeated")
        self.assertEqual(d.admit("  ")[1], "empty")
        long = " ".join(f"word{i}" for i in range(400))
        self.assertIsNone(d.admit(long)[1])
        self.assertEqual(d.admit(long + " extra")[1], "near")

    def test_tokens_and_cost(self) -> None:
        self.assertEqual(estimate_tokens("abcde"), 2)
        usd = dossier_cost_usd(
            [50_000, 300_000], PRICE, output_tokens=1_000, prompt_overhead=1_000, input_cap=100_000
        )
        # in: 51k + 101k = 152k * 0.5 = 0.076; out: 2k * 2.0 = 0.004
        self.assertAlmostEqual(usd, 0.08)


class FakeWeb:
    def __init__(self, bodies: dict[str, bytes], pages: dict[str, str]) -> None:
        self.bodies = bodies
        self.pages = pages
        self.fetched: list[str] = []

    def get(self, url: str) -> bytes | None:
        return self.bodies.get(url)

    def page(self, url: str) -> Page | None:
        self.fetched.append(url)
        if url not in self.pages:
            return None
        kind = "pdf" if url.endswith(".pdf") else "html"
        return Page(url, self.pages[url], datetime(2026, 12, 8, tzinfo=UTC), "f" * 64, kind)


class CliTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        db = self.tmp / "s.sqlite"
        env = {k: v for k, v in os.environ.items() if not k.startswith("DM_")}
        env["DM_DATABASE_URL"] = f"sqlite+pysqlite:///{db}"
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        cwd = os.getcwd()
        os.chdir(self.tmp)
        self.addCleanup(os.chdir, cwd)
        engine = sa.create_engine(env["DM_DATABASE_URL"])
        cli.create_all(engine)
        with engine.begin() as c:
            for eid, status in ((1, "in_scope"), (2, "out_of_scope")):
                c.execute(
                    sa.text(
                        "INSERT INTO entity (id, scope_id, name, primary_domain, status) "
                        "VALUES (:i, 'example', 'E', :d, :s)"
                    ),
                    {"i": eid, "d": f"e{eid}.test", "s": status},
                )
            c.execute(
                sa.text(
                    "INSERT INTO snapshot (id, entity_id, url, final_url, content_type, sha256, "
                    "fetched_at, source_kind) VALUES (1, 1, 'https://e1.test/', "
                    "'https://e1.test/', 'text/html', :h, '2026-11-01 10:00:00', 'web')"
                ),
                {"h": "a" * 64},
            )
            # Two overlapping chunks: the overlap must not repeat.
            for seq, body, start, end in ((0, PROSE[:50], 0, 50), (1, PROSE[40:], 40, len(PROSE))):
                c.execute(
                    sa.text(
                        "INSERT INTO chunk (snapshot_id, seq, text, heading_path, char_start, "
                        "char_end) VALUES (1, :q, :t, '[]', :s, :e)"
                    ),
                    {"q": seq, "t": body, "s": start, "e": end},
                )
        engine.dispose()

    def run_step(self, web: FakeWeb | None, page_cap: int = 3) -> dict[str, object]:
        out = self.tmp / "out"
        cli.run_dossier_sources(
            EXAMPLE_SCOPE,
            out,
            status="in_scope",
            page_cap=page_cap,
            live=web is not None,
            price=PRICE,
            input_cap=100_000,
            output_tokens=1_000,
            prompt_overhead=1_000,
            web=web,
        )
        return json.loads((out / "report.json").read_text())

    def test_stored_only(self) -> None:
        report = self.run_step(None)
        self.assertEqual(report["entities"], 1)
        self.assertEqual(report["pages"], 1)
        self.assertEqual(report["spend_usd"], 0)
        line = json.loads((self.tmp / "out" / "1" / "pages.jsonl").read_text())
        self.assertEqual(line["text"], PROSE)
        self.assertEqual(line["sha256"], "a" * 64)
        self.assertTrue(line["retrieved_utc"].startswith("2026-11-01T10:00:00"))

    def rebuilt(self, *chunks: tuple[str, int, int | None]) -> str:
        """Text of the stored page when it holds ``chunks`` of (text, char_start, page)."""
        engine = sa.create_engine(os.environ["DM_DATABASE_URL"])
        self.addCleanup(engine.dispose)
        with engine.begin() as c:
            c.execute(sa.text("DELETE FROM chunk"))
            for seq, (body, start, page) in enumerate(chunks):
                c.execute(
                    sa.text(
                        "INSERT INTO chunk (snapshot_id, seq, text, page, heading_path, "
                        "char_start, char_end) VALUES (1, :q, :t, :p, '[]', :s, :e)"
                    ),
                    {"q": seq, "t": body, "p": page, "s": start, "e": start + len(body)},
                )
        (page_read,) = dossier_sources.stored_pages(engine, 1)
        return page_read.markdown

    def test_stored_pdf_keeps_every_page(self) -> None:
        # Offsets restart on each page; the short pages lie inside the first page's range.
        text = self.rebuilt(("first page, long", 0, 1), ("second", 0, 2), ("third one", 3, 3))
        self.assertEqual(text, "first page, long\n\nsecond\n\nthird one")

    def test_stored_pdf_skips_overlap_inside_a_page_only(self) -> None:
        text = self.rebuilt(
            ("abcdef", 0, 1), ("efgh", 4, 1), ("ABCDEF", 0, 2), ("EFGH", 4, 2), ("FG", 5, 2)
        )
        self.assertEqual(text, "abcdefgh\n\nABCDEFGH")

    def test_stored_pdf_gap_inside_a_page_is_a_block_break(self) -> None:
        text = self.rebuilt(("a long first page", 0, 1), ("abc", 0, 2), ("xyz", 9, 2))
        self.assertEqual(text, "a long first page\n\nabc\n\nxyz")

    def test_stored_chunks_without_page_number_are_one_page(self) -> None:
        text = self.rebuilt(("abcdef", 0, None), ("efgh", 4, None), ("xyz", 20, None))
        self.assertEqual(text, "abcdefgh\n\nxyz")

    def test_sitemap_pages_ranked_capped_and_written(self) -> None:
        sitemap = (
            b"<urlset><url><loc>https://e1.test/</loc></url>"
            b"<url><loc>https://e1.test/team</loc></url>"
            b"<url><loc>https://e1.test/news</loc></url>"
            b"<url><loc>https://e1.test/docs/price-list.pdf</loc></url></urlset>"
        )
        web = FakeWeb(
            {"https://e1.test/sitemap.xml": sitemap},
            {
                "https://e1.test/docs/price-list.pdf": "Price list for certified work, 2026.",
                "https://e1.test/team": PROSE,  # duplicate of the stored page
            },
        )
        report = self.run_step(web)
        self.assertEqual(
            web.fetched, ["https://e1.test/docs/price-list.pdf", "https://e1.test/team"]
        )
        self.assertEqual(report["pages"], 3)
        self.assertEqual(report["pdfs"], 1)
        self.assertEqual(report["capped_entities"], 1)
        self.assertEqual(report["dropped_duplicates"], 1)
        bundle = (self.tmp / "out" / "1" / "bundle.md").read_text()
        self.assertIn("# Source: https://e1.test/docs/price-list.pdf", bundle)
        self.assertEqual(bundle.count(PROSE), 1)

    def test_live_web_respects_robots(self) -> None:
        robots = b"User-agent: *\nDisallow: /private\nSitemap: https://e1.test/s.xml\n"
        waits: list[str] = []

        def get_bytes(url: str, limit: int) -> tuple[int, bytes]:
            return (200, robots) if url.endswith("/robots.txt") else (200, b"<urlset/>")

        def html(url: str) -> Page:
            return dossier_sources.page_from_body(url, b"x", "x", "html")

        web = LiveWeb(
            user_agent="ua",
            wait=waits.append,
            set_interval=lambda h, s: None,
            get_bytes=get_bytes,
            fetch_html=html,
            fetch_pdf=html,
            echo=lambda s: None,
        )
        entity = dossier_sources.EntityRef(1, "e1.test", "E", "in_scope")
        self.assertEqual(web.sitemaps(entity), ["https://e1.test/s.xml"])
        self.assertIsNone(web.page("https://e1.test/private/x"))
        self.assertIsNotNone(web.page("https://e1.test/ok"))
        self.assertEqual(waits, ["https://e1.test/robots.txt", "https://e1.test/ok"])

    def _robots_web(self, robots: object, waits: list[str]) -> LiveWeb:
        def get_bytes(url: str, limit: int) -> tuple[int, bytes]:
            if url.endswith("/robots.txt"):
                if isinstance(robots, Exception):
                    raise robots
                assert isinstance(robots, tuple)
                return robots
            return (200, b"x")

        def html(url: str) -> Page:
            return dossier_sources.page_from_body(url, b"x", "x", "html")

        return LiveWeb(
            user_agent="ua",
            wait=waits.append,
            set_interval=lambda h, s: None,
            get_bytes=get_bytes,
            fetch_html=html,
            fetch_pdf=html,
            echo=lambda s: None,
        )

    def test_live_web_robots_5xx_disallows(self) -> None:
        web = self._robots_web((503, b""), [])
        self.assertIsNone(web.page("https://e1.test/ok"))

    def test_live_web_robots_error_disallows(self) -> None:
        web = self._robots_web(OSError("down"), [])
        self.assertIsNone(web.page("https://e1.test/ok"))

    def test_live_web_robots_404_allows(self) -> None:
        web = self._robots_web((404, b""), [])
        self.assertIsNotNone(web.page("https://e1.test/ok"))


class LiveWebRobotsRedirectTest(unittest.TestCase):
    """DOSSIER-569 residual: robots.txt redirects follow RFC 9309 via RobotsPolicy."""

    def _web(
        self, hops: dict[str, tuple[int, bytes, str | None]], waits: list[str], echoes: list[str]
    ) -> LiveWeb:
        def get_robots(url: str) -> tuple[int, bytes, str | None]:
            return hops[url]

        def html(url: str) -> Page:
            return dossier_sources.page_from_body(url, b"x", "x", "html")

        return LiveWeb(
            user_agent="ua",
            wait=waits.append,
            set_interval=lambda h, s: None,
            get_bytes=lambda url, limit: (200, b"x"),
            fetch_html=html,
            fetch_pdf=html,
            echo=echoes.append,
            get_robots=get_robots,
        )

    def test_301_then_200_records_sitemaps_for_original_origin(self) -> None:
        waits: list[str] = []
        hops = {
            "https://e1.test/robots.txt": (301, b"", "https://www.e1.test/robots.txt"),
            "https://www.e1.test/robots.txt": (
                200,
                b"User-agent: *\nDisallow: /private\nSitemap: https://www.e1.test/s.xml\n",
                None,
            ),
        }
        web = self._web(hops, waits, [])
        entity = dossier_sources.EntityRef(1, "e1.test", "E", "in_scope")
        self.assertEqual(web.sitemaps(entity), ["https://www.e1.test/s.xml"])
        self.assertEqual(waits, ["https://e1.test/robots.txt", "https://www.e1.test/robots.txt"])
        self.assertIsNone(web.page("https://e1.test/private/x"))
        self.assertIsNotNone(web.page("https://e1.test/ok"))

    def test_six_redirects_disallow_host(self) -> None:
        hops: dict[str, tuple[int, bytes, str | None]] = {
            f"https://e1.test/r{i}/robots.txt": (301, b"", f"https://e1.test/r{i + 1}/robots.txt")
            for i in range(10)
        }
        hops["https://e1.test/robots.txt"] = (301, b"", "https://e1.test/r0/robots.txt")
        echoes: list[str] = []
        waits: list[str] = []
        web = self._web(hops, waits, echoes)
        self.assertIsNone(web.page("https://e1.test/ok"))
        self.assertIn("skipped https://e1.test/ok robots", echoes)
        self.assertEqual(len(waits), 6)

    def test_redirect_loop_disallows(self) -> None:
        hops = {
            "https://e1.test/robots.txt": (302, b"", "https://www.e1.test/robots.txt"),
            "https://www.e1.test/robots.txt": (302, b"", "https://e1.test/robots.txt"),
        }
        echoes: list[str] = []
        web = self._web(hops, [], echoes)
        self.assertIsNone(web.page("https://e1.test/ok"))
        self.assertIn("skipped https://e1.test/ok robots", echoes)


if __name__ == "__main__":
    unittest.main()
