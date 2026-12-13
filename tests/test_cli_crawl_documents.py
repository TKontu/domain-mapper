"""Tests for PDF documents in ``landscape crawl`` and ``rechunk`` (SO-01); offline fakes only.

The page fake of :mod:`tests.test_cli_crawl_entities` is reused; a second loopback server plays
both the entity's site (GET) and MinerU's ``/file_parse`` (POST).
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import sqlalchemy as sa
from sqlalchemy.orm import Session
from tests import test_cli_crawl_entities as entity_tests
from tests.test_cli_crawl_entities import SCOPE_ID

from adapters import document_fetcher
from app import cli
from core.chunk_store import ChunkRow
from core.digest import build_digest
from core.runs import WorkUnit
from core.snapshot_store import SnapshotRow

PDF = b"%PDF-1.7\n\x00\xff"
A = "http://a.example.com"


class _Docs(ThreadingHTTPServer):
    fetched: list[str]
    agents: set[str | None]
    parses = 0
    broken = False
    same_body = False  # every PDF has the same bytes


class _Handler(BaseHTTPRequestHandler):
    server: _Docs

    def log_message(self, *args: object) -> None:
        pass

    def do_GET(self) -> None:  # noqa: N802
        self.server.fetched.append(f"http://{self.headers['Host']}{self.path}")
        self.server.agents.add(self.headers["User-Agent"])
        if self.path == "/off.pdf":
            self.send_response(302)
            self.send_header("Location", "http://other.invalid/x.pdf")
            self.end_headers()
        elif self.path == "/to-blocked.pdf":
            self.send_response(302)
            self.send_header("Location", "/blocked/x.pdf")
            self.end_headers()
        elif self.path == "/to-page":
            self.send_response(302)
            self.send_header("Location", "/blocked/page")
            self.end_headers()
        elif self.path == "/":
            self._send(anchors("/about", "/to-page", "/blocked/page").encode(), "text/html")
        elif self.path == "/html.pdf":
            self._send(b"<html>gone</html>", "text/html")
        else:
            self._send(
                PDF + (b"" if self.server.same_body else self.path.encode()), "application/pdf"
            )

    def do_POST(self) -> None:  # noqa: N802
        self.rfile.read(int(self.headers["Content-Length"]))
        self.server.parses += 1
        if self.server.broken:
            self.send_error(503)
            return
        entries = [
            {"type": "text", "text": "Widget terms", "page_idx": 0},
            {"type": "text", "text": "Widget warranty", "page_idx": 2},
        ]
        result = {"results": {"document": {"content_list": json.dumps(entries)}}}
        self._send(json.dumps(result).encode(), "application/json")

    def _send(self, body: bytes, ctype: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def anchors(*hrefs: str) -> str:
    return "<html><body>" + "".join(f'<a href="{h}">x</a>' for h in hrefs) + "</body></html>"


class DocumentCrawlTest(unittest.TestCase):
    seed = entity_tests.EntityCrawlCliTest.seed
    crawl = entity_tests.EntityCrawlCliTest.crawl
    scope_with_crawl = entity_tests.EntityCrawlCliTest.scope_with_crawl
    snapshots = entity_tests.EntityCrawlCliTest.snapshots
    crawl_run_ids = entity_tests.EntityCrawlCliTest.crawl_run_ids

    def setUp(self) -> None:
        entity_tests.EntityCrawlCliTest.setUp(self)  # type: ignore[arg-type]
        self.docs = _Docs(("127.0.0.1", 0), _Handler)
        self.docs.fetched = []
        self.docs.agents = set()
        threading.Thread(target=self.docs.serve_forever, daemon=True).start()
        self.addCleanup(self.docs.server_close)
        self.addCleanup(self.docs.shutdown)
        port = self.docs.server_address[1]
        self.mineru = f"http://127.0.0.1:{port}"
        os.environ["MINERU_URL"] = self.mineru  # the base class restores the environment
        resolve = mock.patch.object(
            document_fetcher, "_public_addresses", lambda host, _port: [("127.0.0.1", port)]
        )
        resolve.start()
        self.addCleanup(resolve.stop)

    def run_crawl(self, body: str):
        return self.crawl("--entity-scheme", "http", scope=self.scope_with_crawl(body))

    def rows(self) -> tuple[list[SnapshotRow], list[ChunkRow]]:
        engine = sa.create_engine(f"sqlite+pysqlite:///{self.db}")
        try:
            with Session(engine) as session:
                pdfs = session.scalars(
                    sa.select(SnapshotRow)
                    .where(SnapshotRow.content_type == "application/pdf")
                    .order_by(SnapshotRow.id)
                ).all()
                chunks = session.scalars(
                    sa.select(ChunkRow)
                    .where(ChunkRow.snapshot_id.in_([p.id for p in pdfs]))
                    .order_by(ChunkRow.id)
                ).all()
                return list(pdfs), list(chunks)
        finally:
            engine.dispose()

    def unit_hashes(self) -> list[str]:
        engine = sa.create_engine(f"sqlite+pysqlite:///{self.db}")
        try:
            with Session(engine) as session:
                return list(session.scalars(sa.select(WorkUnit.input_hash)))
        finally:
            engine.dispose()

    def test_option_off_keeps_urls_output_and_unit_hash(self) -> None:
        del os.environ["MINERU_URL"]
        self.seed([(SCOPE_ID, "a.example.com")])
        self.state.pages[f"{A}/"] = anchors("/a.pdf", "/p")
        result = self.run_crawl("crawl: {max_pages: 3, discover_links: true}")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.state.scrapes, [f"{A}/", f"{A}/p"])
        self.assertEqual(self.docs.fetched, [])
        # The literal policy JSON of the base revision, so a stored unit stays done.
        policy = '{"discover_links": true, "max_pages": 3, "priority_paths": []}'
        expected = hashlib.sha256(f"{SCOPE_ID}\0a.example.com\0http\0{policy}".encode())
        self.assertEqual(self.unit_hashes(), [expected.hexdigest()])

    def test_documents_up_to_the_cap_beside_a_full_page_budget(self) -> None:
        self.seed([(SCOPE_ID, "a.example.com")])
        self.state.pages[f"{A}/"] = anchors("/1.pdf", "/p", "/q", "/1.pdf#page=2", "/2.PDF")
        self.state.pages[f"{A}/p"] = anchors("/3.pdf", "/4.pdf")
        result = self.run_crawl("crawl: {max_pages: 2, max_documents: 3, discover_links: true}")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.state.scrapes, [f"{A}/", f"{A}/p"])
        self.assertEqual(self.docs.fetched, [f"{A}/1.pdf", f"{A}/2.PDF", f"{A}/3.pdf"])
        self.assertNotIn(self.mineru, result.output)

    def test_snapshot_raw_bytes_pages_and_digest(self) -> None:
        entity = self.seed([(SCOPE_ID, "a.example.com")])[0]
        self.state.pages[f"{A}/"] = anchors("/1.pdf")
        result = self.run_crawl("crawl: {max_documents: 1}")  # needs no discover_links
        self.assertEqual(result.exit_code, 0, result.output)
        (snapshot,), chunks = self.rows()
        self.assertEqual(snapshot.entity_id, entity)
        self.assertEqual(snapshot.sha256, hashlib.sha256(PDF + b"/1.pdf").hexdigest())
        self.assertIsNotNone(snapshot.run_id)
        raw = cli.FilesystemBlobStore(self.raw).get(snapshot.sha256)
        self.assertEqual(raw, PDF + b"/1.pdf")
        self.assertEqual(
            [(c.page, c.text) for c in chunks], [(1, "Widget terms"), (3, "Widget warranty")]
        )
        engine = sa.create_engine(f"sqlite+pysqlite:///{self.db}")
        try:
            digest = build_digest(engine, entity)
        finally:
            engine.dispose()
        self.assertIn(f"] {A}/1.pdf\n", digest.text)
        self.assertIn("Widget warranty", digest.text)

    def test_robots_and_off_site_documents_are_not_fetched(self) -> None:
        self.seed([(SCOPE_ID, "a.example.com")])
        self.state.pages[f"{A}/"] = anchors(
            "/blocked/1.pdf", "http://other.invalid/2.pdf", "/off.pdf", "/to-blocked.pdf", "/3.pdf"
        )
        result = self.run_crawl("crawl: {max_documents: 5}")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.docs.fetched, [f"{A}/off.pdf", f"{A}/to-blocked.pdf", f"{A}/3.pdf"])
        self.assertIn(f"skipped {A}/blocked/1.pdf robots", result.output)
        self.assertIn(f"skipped {A}/off.pdf redirect_refused", result.output)
        self.assertIn(f"skipped {A}/to-blocked.pdf redirect_refused", result.output)
        self.assertEqual(len(self.rows()[0]), 1)

    def test_html_under_a_pdf_address_is_a_skip_without_a_row(self) -> None:
        self.seed([(SCOPE_ID, "a.example.com")])
        self.state.pages[f"{A}/"] = anchors("/html.pdf")
        result = self.run_crawl("crawl: {max_documents: 5}")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(f"skipped {A}/html.pdf not_pdf", result.output)
        self.assertEqual(len(self.snapshots()), 1)

    def test_parser_failure_keeps_the_snapshot_and_rechunk_adds_chunks(self) -> None:
        self.seed([(SCOPE_ID, "a.example.com")])
        self.state.pages[f"{A}/"] = anchors("/1.pdf")
        self.docs.broken = True
        result = self.run_crawl("crawl: {max_documents: 1}")
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn(f"error {A}/1.pdf MineruError: HTTP 503", result.output)
        snapshots, chunks = self.rows()
        self.assertEqual((len(snapshots), chunks), (1, []))

        self.docs.broken = False
        fetched = list(self.docs.fetched)
        args = ["rechunk", "--scope", str(self.plain_scope)]
        del os.environ["MINERU_URL"]
        result = self.runner.invoke(cli.app, args)
        self.assertIn("parse error", result.output)  # as before: no parser for the type
        os.environ["MINERU_URL"] = self.mineru
        result = self.runner.invoke(cli.app, args)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertNotIn(self.mineru, result.output)
        self.assertEqual([c.page for c in self.rows()[1]], [1, 3])
        self.assertEqual(self.docs.fetched, fetched)

    def test_missing_or_bad_mineru_url_exits_2_before_any_fetch(self) -> None:
        self.seed([(SCOPE_ID, "a.example.com")])
        for value in ("", "ftp://hidden.invalid"):
            os.environ["MINERU_URL"] = value
            result = self.run_crawl("crawl: {max_documents: 1}")
            self.assertEqual(result.exit_code, 2, result.output)
            self.assertIn("MINERU_URL", result.output)
            self.assertNotIn("hidden", result.output)
        self.assertEqual(self.state.scrapes, [])
        self.assertEqual(self.crawl_run_ids(), [])

    def direct(self, *args: str, scope: str | None = None):
        """``landscape crawl`` as a user calls it: no page service asked for, none configured."""
        os.environ.pop("FIRECRAWL_URL", None)
        return self.runner.invoke(
            cli.app, ["crawl", "--scope", scope or str(self.plain_scope), *args]
        )

    def test_pages_name_the_client_by_default_and_need_no_page_service(self) -> None:
        entity = self.seed([(SCOPE_ID, "a.example.com")])[0]
        scope = self.scope_with_crawl("crawl: {max_pages: 5, discover_links: true}")
        result = self.direct("--entity-scheme", "http", scope=scope)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.state.scrapes, [])
        # robots.txt is asked for the link and for the redirect target before either is requested.
        self.assertEqual(self.docs.fetched, [f"{A}/", f"{A}/about", f"{A}/to-page"])
        self.assertEqual(self.docs.agents, {cli.USER_AGENT})
        self.assertIn(f"skipped {A}/to-page redirect_refused", result.output)
        self.assertIn(f"skipped {A}/blocked/page robots", result.output)
        self.assertIn(f"skipped {A}/about not_html", result.output)
        self.assertEqual(self.snapshots(), [(entity, f"{A}/")])

    def test_url_targets_name_the_client_by_default(self) -> None:
        for extra in ((), ("--direct",)):  # --direct is the default now and changes nothing
            self.docs.fetched.clear()
            result = self.direct(*extra, "--url", f"{A}/", "--url", f"{A}/to-page")
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertEqual(self.docs.fetched, [f"{A}/", f"{A}/to-page"])
            self.assertIn(f"skipped {A}/to-page redirect_refused", result.output)
            self.assertNotIn("page service", result.output)
        self.assertEqual(self.docs.agents, {cli.USER_AGENT})
        self.assertEqual(self.snapshots(), [(None, f"{A}/")] * 2)

    def test_page_service_needs_a_reason_and_prints_it(self) -> None:
        args = ["crawl", "--scope", str(self.plain_scope), "--url", f"{A}/"]
        for bad in (["--page-service", " "], ["--page-service", "scripts", "--direct"]):
            result = self.runner.invoke(cli.app, [*args, *bad])
            self.assertEqual(result.exit_code, 2, result.output)
            self.assertIn("--page-service", result.output)
        self.assertEqual(self.state.scrapes, [])
        result = self.runner.invoke(cli.app, [*args, "--page-service", "built by scripts"])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("page service (does not name this client): built by scripts", result.stderr)
        self.assertEqual((self.state.scrapes, self.docs.fetched), ([f"{A}/"], []))

    def test_dossier_pages_name_the_client_by_default(self) -> None:
        del os.environ["FIRECRAWL_URL"]
        robots = (200, entity_tests.ROBOTS_DISALLOW_BLOCKED, None)
        with mock.patch.object(cli, "get_robots", lambda url, **_: robots):
            web = cli._live_dossier_web(cli.ExcludedDomains())
            page = web.page(f"{A}/")
            assert page is not None
            self.assertEqual(page.url, f"{A}/")
            self.assertIsNone(web.page(f"{A}/to-page"))  # robots.txt forbids the redirect target
        self.assertEqual(self.docs.fetched, [f"{A}/", f"{A}/to-page"])
        self.assertEqual(self.docs.agents, {cli.USER_AGENT})

    def test_the_client_name_is_generic_and_the_one_asked_of_robots(self) -> None:
        self.assertRegex(cli.USER_AGENT, r"^research-crawler/1\.0 \([^@:/]+\)$")
        self.assertNotRegex(cli.USER_AGENT.lower(), "domain|mapper")
        named = b"User-agent: research-crawler\nDisallow: /\n\nUser-agent: *\nAllow: /\n"
        with mock.patch.object(cli, "get_robots", lambda url, **_: (200, named, None)):
            result = self.direct("--url", f"{A}/")
        self.assertIn(f"skipped {A}/ robots", result.output)
        self.assertEqual(self.docs.fetched, [])
