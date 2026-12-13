"""Tests for entity-driven ``landscape crawl`` (CR-04); offline fakes only.

A local ``http.server`` plays Firecrawl's ``/v1/scrape`` API only; ``robots.txt`` is a patched
``app.cli.get_robots`` fake (no page URL is fetched directly: the fetcher is Firecrawl). The
database is a temp SQLite file and the raw store a temp directory. Entity hosts use
``example.com``/``.invalid`` only (D-003).
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

import sqlalchemy as sa
import yaml
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from app.cli import app
from core.entity_store import STATUS_UNSCREENED, Entity
from core.runs import DONE, FAILED, Run, WorkUnit, create_all
from core.snapshot_store import SnapshotRow

EXAMPLE_SCOPE = str(Path(__file__).resolve().parent.parent / "scopes" / "_example")
SCOPE_ID = "example"
HTML = "<html><head><title>T</title></head><body><h1>Guide</h1><p>Widgets here.</p></body></html>"
ROBOTS_DISALLOW_ALL = b"User-agent: *\nDisallow: /\n"
ROBOTS_DISALLOW_BLOCKED = b"User-agent: *\nDisallow: /blocked\n"


class _State:
    def __init__(self) -> None:
        self.scrapes: list[str] = []
        self.pages: dict[str, str] = {}  # URL -> rawHtml; others serve HTML titled with the URL
        self.statuses: dict[str, int] = {}  # URL -> metadata.statusCode; default 200
        self.final_urls: dict[str, str] = {}  # URL -> metadata.url (redirect target); default URL
        self.broken: set[str] = set()  # URLs whose scrape fails


def _handler(state: _State) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:  # silence
            pass

        def do_POST(self) -> None:  # noqa: N802 - http.server API
            length = int(self.headers.get("Content-Length", "0"))
            url = json.loads(self.rfile.read(length))["url"]
            state.scrapes.append(url)
            host = urlsplit(url).hostname or ""
            if host.startswith("broken.") or url in state.broken:
                payload = {"success": False, "error": "scrape failed"}
            else:
                payload = {
                    "success": True,
                    "data": {
                        # A title of its own: an equal page would be a repeat (CRAWL-711).
                        "rawHtml": state.pages.get(url, HTML.replace(">T<", f">{url}<")),
                        "metadata": {
                            "statusCode": state.statuses.get(url, 200),
                            "url": state.final_urls.get(url, url),
                        },
                    },
                }
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler


def fake_robots(url: str, *, user_agent: str = "", timeout_s: float = 0.0) -> tuple[int, bytes]:
    """Hosts named ``blocked.*`` disallow everything; other hosts disallow only ``/blocked``."""
    host = urlsplit(url).hostname or ""
    if host.startswith("blocked."):
        return 200, ROBOTS_DISALLOW_ALL
    return 200, ROBOTS_DISALLOW_BLOCKED


class EntityCrawlCliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = CliRunner()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.state = _State()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(self.state))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.db = self.tmp / "crawl.sqlite"
        self.raw = self.tmp / "raw"
        clean = {k: v for k, v in os.environ.items() if not k.startswith("DM_")}
        clean.update(
            {
                "FIRECRAWL_URL": self.base + "/",
                "DM_DATABASE_URL": f"sqlite+pysqlite:///{self.db}",
                "RAW_STORE_DIR": str(self.raw),
            }
        )
        env = mock.patch.dict(os.environ, clean, clear=True)
        env.start()
        self.addCleanup(env.stop)
        interval = mock.patch.object(cli, "CRAWL_MIN_INTERVAL_S", 0.0)
        interval.start()
        self.addCleanup(interval.stop)
        robots = mock.patch.object(cli, "get_robots", fake_robots)
        robots.start()
        self.addCleanup(robots.stop)
        cwd = os.getcwd()
        os.chdir(self.tmp)  # no stray .env
        self.addCleanup(os.chdir, cwd)
        # CR-04 behaviour: a pack without a `crawl` section crawls the homepage only.
        self.plain_scope = self.tmp / "plain-scope"
        self.plain_scope.mkdir()
        for name in ("scope.yaml", "rubric.yaml"):
            shutil.copy(Path(EXAMPLE_SCOPE) / name, self.plain_scope / name)
        scope_file = self.plain_scope / "scope.yaml"
        data = yaml.safe_load(scope_file.read_text(encoding="utf-8"))
        data.pop("crawl", None)
        scope_file.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    def seed(self, rows: list[tuple[str, str]]) -> list[int]:
        """Insert ``(scope_id, primary_domain)`` entities in order; return their ids."""
        engine = sa.create_engine(f"sqlite+pysqlite:///{self.db}")
        ids: list[int] = []
        try:
            create_all(engine)
            with Session(engine) as session, session.begin():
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
        finally:
            engine.dispose()
        return ids

    def crawl(self, *extra: str, scope: str | None = None):
        return self.runner.invoke(app, ["crawl", "--scope", scope or str(self.plain_scope), "--page-service", "offline fake", *extra])

    def scope_with_crawl(self, body: str) -> str:
        """Copy the no-crawl pack into a fresh directory and append a ``crawl`` section."""
        root = Path(tempfile.mkdtemp(dir=self.tmp))
        for name in ("scope.yaml", "rubric.yaml"):
            shutil.copy(self.plain_scope / name, root / name)
        path = root / "scope.yaml"
        path.write_text(path.read_text(encoding="utf-8") + "\n" + body, encoding="utf-8")
        return str(root)

    def snapshots(self) -> list[tuple[int | None, str]]:
        engine = sa.create_engine(f"sqlite+pysqlite:///{self.db}")
        try:
            with Session(engine) as session:
                return [
                    (row.entity_id, row.url)
                    for row in session.scalars(sa.select(SnapshotRow).order_by(SnapshotRow.id))
                ]
        finally:
            engine.dispose()

    def snapshot_rows(self) -> list[SnapshotRow]:
        engine = sa.create_engine(f"sqlite+pysqlite:///{self.db}")
        try:
            with Session(engine) as session:
                return list(session.scalars(sa.select(SnapshotRow).order_by(SnapshotRow.id)))
        finally:
            engine.dispose()

    def crawl_run_ids(self) -> list[int]:
        engine = sa.create_engine(f"sqlite+pysqlite:///{self.db}")
        try:
            with Session(engine) as session:
                return [
                    r.id
                    for r in session.scalars(
                        sa.select(Run).where(Run.stage == "crawl").order_by(Run.id)
                    )
                ]
        finally:
            engine.dispose()

    def test_snapshots_carry_the_crawl_run_id(self) -> None:
        self.seed([(SCOPE_ID, "a.example.com")])
        result = self.crawl()
        self.assertEqual(result.exit_code, 0, result.output)
        snaps = self.snapshot_rows()
        run_ids = self.crawl_run_ids()
        self.assertEqual(len(run_ids), 1)
        self.assertTrue(snaps)
        for snap in snaps:
            self.assertEqual(snap.run_id, run_ids[0])

    def test_crawls_scope_entities_in_id_order_with_entity_ids(self) -> None:
        a_id, t_id, b_id = self.seed(
            [
                (SCOPE_ID, "a.example.com"),
                ("other", "t.example.com"),
                (SCOPE_ID, "b.example.com"),
            ]
        )
        a_url, b_url = "https://a.example.com/", "https://b.example.com/"
        result = self.crawl()
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.state.scrapes, [a_url, b_url])
        self.assertEqual(self.snapshots(), [(a_id, a_url), (b_id, b_url)])
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 3, result.stdout)
        self.assertEqual(lines[2], "pages by status: unscreened 2")  # CR-350
        self.assertTrue(lines[0].startswith(f"ok {a_url} snapshot="), lines[0])
        self.assertTrue(lines[1].startswith(f"ok {b_url} snapshot="), lines[1])
        self.assertNotIn("t.example.com", result.stdout)

    def test_entity_crawl_runs_the_boilerplate_strip_per_entity(self) -> None:
        a_id, b_id = self.seed([(SCOPE_ID, "a.example.com"), (SCOPE_ID, "b.example.com")])
        with mock.patch.object(cli, "strip_entity_boilerplate", return_value=2) as strip:
            result = self.crawl()
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual([c.args[1] for c in strip.call_args_list], [a_id, b_id])
        self.assertIn(f"boilerplate entity={a_id} removed=2", result.stdout)

    def test_limit_fetches_at_most_n(self) -> None:
        a_id, b_id = self.seed([(SCOPE_ID, "a.example.com"), (SCOPE_ID, "b.example.com")])
        a_url = "https://a.example.com/"
        result = self.crawl("--limit", "1")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.state.scrapes, [a_url])
        self.assertEqual(self.snapshots(), [(a_id, a_url)])
        self.assertNotEqual(a_id, b_id)

    def test_no_crawl_section_fetches_homepage_only(self) -> None:
        a_id = self.seed([(SCOPE_ID, "a.example.com")])[0]
        url = "https://a.example.com/"
        result = self.crawl()
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.state.scrapes, [url])
        self.assertEqual(self.snapshots(), [(a_id, url)])

    def test_example_policy_fetches_homepage_then_priority_paths(self) -> None:
        a_id, b_id = self.seed([(SCOPE_ID, "a.example.com"), (SCOPE_ID, "b.example.com")])
        result = self.crawl(scope=EXAMPLE_SCOPE)
        self.assertEqual(result.exit_code, 0, result.output)
        expected = [
            "https://a.example.com/",
            "https://a.example.com/about",
            "https://a.example.com/services",
            "https://b.example.com/",
            "https://b.example.com/about",
            "https://b.example.com/services",
        ]
        self.assertEqual(self.state.scrapes, expected)
        self.assertEqual(
            self.snapshots(),
            [
                (a_id, expected[0]),
                (a_id, expected[1]),
                (a_id, expected[2]),
                (b_id, expected[3]),
                (b_id, expected[4]),
                (b_id, expected[5]),
            ],
        )
        ok_lines = [line for line in result.stdout.splitlines() if line.startswith("ok ")]
        self.assertEqual(len(ok_lines), len(expected), result.stdout)
        # Identical fixture pages: each entity's 3 pages share one chunk, two copies go (EQ-02).
        self.assertIn(f"boilerplate entity={a_id} removed=2", result.stdout)
        self.assertIn(f"boilerplate entity={b_id} removed=2", result.stdout)

    def test_policy_is_truncated_at_max_pages(self) -> None:
        scope = self.scope_with_crawl("crawl:\n  max_pages: 2\n  priority_paths: [/a, /b]\n")
        a_id = self.seed([(SCOPE_ID, "a.example.com")])[0]
        result = self.crawl(scope=scope)
        self.assertEqual(result.exit_code, 0, result.output)
        expected = ["https://a.example.com/", "https://a.example.com/a"]
        self.assertEqual(self.state.scrapes, expected)
        self.assertEqual(self.snapshots(), [(a_id, expected[0]), (a_id, expected[1])])

    def test_limit_counts_entities_not_pages(self) -> None:
        a_id, b_id = self.seed([(SCOPE_ID, "a.example.com"), (SCOPE_ID, "b.example.com")])
        result = self.crawl("--limit", "1", scope=EXAMPLE_SCOPE)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            self.state.scrapes,
            [
                "https://a.example.com/",
                "https://a.example.com/about",
                "https://a.example.com/services",
            ],
        )
        self.assertTrue(all(entity_id == a_id for entity_id, _ in self.snapshots()))
        self.assertNotEqual(a_id, b_id)

    def test_robots_disallow_on_one_priority_path_continues(self) -> None:
        scope = self.scope_with_crawl(
            "crawl:\n  max_pages: 3\n  priority_paths: [/blocked, /after]\n"
        )
        a_id = self.seed([(SCOPE_ID, "a.example.com")])[0]
        result = self.crawl(scope=scope)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("skipped https://a.example.com/blocked robots", result.output)
        expected = ["https://a.example.com/", "https://a.example.com/after"]
        self.assertEqual(self.state.scrapes, expected)
        self.assertEqual(self.snapshots(), [(a_id, expected[0]), (a_id, expected[1])])

    def test_robots_disallow_prints_skipped_and_fetches_nothing(self) -> None:
        self.seed([(SCOPE_ID, "blocked.example.invalid")])
        url = "https://blocked.example.invalid/"
        result = self.crawl()
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(f"skipped {url} robots", result.output)
        self.assertEqual(self.state.scrapes, [])
        self.assertEqual(self.snapshots(), [])

    def test_fetch_error_on_one_entity_continues_and_exits_1(self) -> None:
        broken_id, ok_id = self.seed(
            [(SCOPE_ID, "broken.example.com"), (SCOPE_ID, "a.example.com")]
        )
        broken_url, ok_url = "https://broken.example.com/", "https://a.example.com/"
        result = self.crawl()
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertTrue(
            any(
                line.startswith(f"error {broken_url} FetchError")
                for line in result.output.splitlines()
            ),
            result.output,
        )
        self.assertIn(f"ok {ok_url}", result.output)
        self.assertEqual(self.state.scrapes, [broken_url, ok_url])
        self.assertEqual(self.snapshots(), [(ok_id, ok_url)])
        self.assertNotEqual(broken_id, ok_id)

    def test_zero_entities_prints_entities_0_exits_0_without_setup(self) -> None:
        del os.environ["FIRECRAWL_URL"]  # nothing to crawl needs no fetcher
        result = self.crawl()
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(result.stdout.splitlines(), ["entities 0"])
        self.assertEqual(self.state.scrapes, [])

    def test_scope_pack_error_exits_1_like_resolve_apply(self) -> None:
        broken = self.tmp / "broken-scope"
        broken.mkdir()
        for name in ("scope.yaml", "rubric.yaml"):
            (broken / name).write_text(
                (Path(EXAMPLE_SCOPE) / name).read_text(encoding="utf-8"), encoding="utf-8"
            )
        (broken / "scope.yaml").write_text(
            (broken / "scope.yaml").read_text(encoding="utf-8") + "\nsurprise: 1\n",
            encoding="utf-8",
        )
        result = self.crawl(scope=str(broken))
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("scope.yaml", result.stderr)
        self.assertEqual(self.state.scrapes, [])

    def test_db_setup_failure_exits_2_without_echoing_url(self) -> None:
        os.environ["DM_DATABASE_URL"] = "postgresql+psycopg://user:hunter2@db.invalid:1/x"
        with mock.patch("app.cli.create_db_engine", side_effect=RuntimeError("db.invalid hunter2")):
            result = self.crawl()
        self.assertEqual(result.exit_code, 2, result.output)
        self.assertIn("error: database unavailable (RuntimeError)", result.stderr)
        self.assertNotIn("db.invalid", result.output)
        self.assertNotIn("hunter2", result.output)

    def test_entity_read_failure_exits_2_without_echoing_url(self) -> None:
        self.seed([(SCOPE_ID, "a.example.com")])
        error = sa.exc.OperationalError("select 1", {}, Exception("db.invalid hunter2"))
        with mock.patch.object(cli, "iter_entities", side_effect=error):
            result = self.crawl()
        self.assertEqual(result.exit_code, 2, result.output)
        self.assertIn("error: database unavailable (OperationalError)", result.stderr)
        self.assertNotIn("db.invalid", result.output)
        self.assertNotIn("hunter2", result.output)

    def test_url_mode_ignores_limit_and_writes_null_entity_id(self) -> None:
        self.seed([(SCOPE_ID, "a.example.com")])
        url = "https://c.example.com/"
        result = self.crawl("--url", url, "--limit", "1")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.state.scrapes, [url])
        self.assertEqual(self.snapshots(), [(None, url)])

    def test_crawl_help_mentions_entity_crawl(self) -> None:
        result = self.runner.invoke(app, ["crawl", "--help"])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("entity", result.stdout.lower())

    # --- CR-06: discover_links fills the remaining per-entity budget with same-host links ---

    HOME_LINKS = (
        '<a href="/b">b</a><a href="https://other.invalid/x">x</a><a href="/a">a</a>'
        '<a href="/c#frag">c</a><a href="/d.pdf">d</a><a href="/b">b again</a>'
    )

    def page(self, url: str, body: str) -> None:
        self.state.pages[url] = f"<html><body><h1>P</h1><p>Text.</p>{body}</body></html>"

    def test_discovered_links_fill_budget_in_document_order(self) -> None:
        (eid,) = self.seed([(SCOPE_ID, "alpha.example.com")])
        self.page("https://alpha.example.com/", self.HOME_LINKS)
        scope = self.scope_with_crawl(
            "crawl:\n  max_pages: 4\n  priority_paths: [/a]\n  discover_links: true\n"
        )
        result = self.crawl(scope=scope)
        self.assertEqual(result.exit_code, 0, result.output)
        expected = [f"https://alpha.example.com{p}" for p in ("/", "/a", "/b", "/c")]
        self.assertEqual(self.state.scrapes, expected)
        self.assertEqual(self.snapshots(), [(eid, url) for url in expected])

    def test_scheme_and_trailing_slash_variants_fetched_once(self) -> None:
        self.seed([(SCOPE_ID, "alpha.example.com")])
        self.page(
            "https://alpha.example.com/",
            '<a href="http://alpha.example.com/a">a</a><a href="https://alpha.example.com/a/">a</a>'
            '<a href="/a">a</a><a href="/b">b</a>',
        )
        scope = self.scope_with_crawl("crawl:\n  max_pages: 4\n  discover_links: true\n")
        result = self.crawl(scope=scope)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            self.state.scrapes,
            [
                "https://alpha.example.com/",
                "http://alpha.example.com/a",
                "https://alpha.example.com/b",
            ],
        )

    def test_discover_false_ignores_links(self) -> None:
        self.seed([(SCOPE_ID, "alpha.example.com")])
        self.page("https://alpha.example.com/", self.HOME_LINKS)
        scope = self.scope_with_crawl("crawl:\n  max_pages: 4\n  discover_links: false\n")
        self.crawl(scope=scope)
        self.assertEqual(self.state.scrapes, ["https://alpha.example.com/"])

    def test_links_from_blocked_or_failed_pages_are_not_used(self) -> None:
        self.seed([(SCOPE_ID, "alpha.example.com"), (SCOPE_ID, "broken.example.com")])
        self.page("https://alpha.example.com/", '<a href="/blocked">x</a><a href="/next">n</a>')
        self.page("https://alpha.example.com/blocked", '<a href="/hidden">h</a>')
        self.page("https://broken.example.com/", '<a href="/never">n</a>')
        scope = self.scope_with_crawl("crawl:\n  max_pages: 5\n  discover_links: true\n")
        result = self.crawl(scope=scope)
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("skipped https://alpha.example.com/blocked robots", result.output)
        self.assertEqual(
            self.state.scrapes,
            [
                "https://alpha.example.com/",
                "https://alpha.example.com/next",
                "https://broken.example.com/",
            ],
        )

    def test_budget_is_per_entity_and_limit_counts_entities(self) -> None:
        self.seed([(SCOPE_ID, f"{n}.example.com") for n in ("a1", "a2", "a3")])
        for n in ("a1", "a2", "a3"):
            self.page(f"https://{n}.example.com/", '<a href="/x">x</a><a href="/y">y</a>')
        scope = self.scope_with_crawl("crawl:\n  max_pages: 2\n  discover_links: true\n")
        result = self.crawl("--limit", "2", scope=scope)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            self.state.scrapes,
            [
                "https://a1.example.com/",
                "https://a1.example.com/x",
                "https://a2.example.com/",
                "https://a2.example.com/x",
            ],
        )

    def test_never_fetches_a_url_twice_and_follows_breadth_first(self) -> None:
        self.seed([(SCOPE_ID, "alpha.example.com")])
        self.page("https://alpha.example.com/", '<a href="/p">p</a><a href="/q">q</a>')
        self.page(
            "https://alpha.example.com/p", '<a href="/">h</a><a href="/q">q</a><a href="/r">r</a>'
        )
        scope = self.scope_with_crawl(
            "crawl:\n  max_pages: 10\n  priority_paths: [/p]\n  discover_links: true\n"
        )
        self.crawl(scope=scope)
        self.assertEqual(
            self.state.scrapes,
            [f"https://alpha.example.com{p}" for p in ("/", "/p", "/q", "/r")],
        )

    # --- CR-344: discovered consent/privacy, login/account and job links are fetched last ---

    def crawl_alpha(
        self,
        pages: dict[str, list[str]],
        max_pages: int,
        *,
        priority: str = "[]",
        discover: str = "true",
    ) -> list[str]:
        """Crawl one entity whose ``pages`` map path -> linked hrefs; return the paths fetched."""
        self.seed([(SCOPE_ID, "alpha.example.com")])
        for path, hrefs in pages.items():
            body = "".join(f'<a href="{href}">x</a>' for href in hrefs)
            self.page(f"https://alpha.example.com{path}", body)
        scope = self.scope_with_crawl(
            f"crawl:\n  max_pages: {max_pages}\n  priority_paths: {priority}\n"
            f"  discover_links: {discover}\n"
        )
        self.result = self.crawl(scope=scope)
        return [url.removeprefix("https://alpha.example.com") for url in self.state.scrapes]

    def test_deferred_links_do_not_take_the_budget_of_a_service_link(self) -> None:
        home = ["/privacy-policy", "/login", "/careers", "/services"]
        self.assertEqual(self.crawl_alpha({"/": home}, 2), ["/", "/services"])

    def test_deferred_links_fill_leftover_budget_last_in_discovery_order(self) -> None:
        pages = {"/": ["/login", "/b", "/privacy", "/c"], "/b": ["/jobs", "/d"]}
        self.assertEqual(
            self.crawl_alpha(pages, 10), ["/", "/b", "/c", "/d", "/login", "/privacy", "/jobs"]
        )

    def test_second_level_service_link_beats_a_deferred_homepage_link(self) -> None:
        pages = {"/": ["/login", "/b"], "/b": ["/services"]}
        self.assertEqual(self.crawl_alpha(pages, 3), ["/", "/b", "/services"])

    def test_links_on_a_deferred_page_follow_the_same_rules(self) -> None:
        pages = {"/": ["/careers", "/login"], "/careers": ["/jobs/1", "/team"]}
        self.assertEqual(
            self.crawl_alpha(pages, 10), ["/", "/careers", "/team", "/login", "/jobs/1"]
        )

    def test_priority_path_that_looks_deferred_keeps_its_place(self) -> None:
        pages = {"/": ["/b", "/privacy/", "/login"]}
        self.assertEqual(
            self.crawl_alpha(pages, 4, priority="[/privacy, /a]"), ["/", "/privacy", "/a", "/b"]
        )

    def test_deferred_accounting_counts_failures_and_never_repeats(self) -> None:
        self.state.broken.add("https://alpha.example.com/login")
        self.state.statuses["https://alpha.example.com/b"] = 404
        links = ["/login", "/login/", "/b", "/privacy/", "/privacy", "/jobs", "/careers"]
        pages = {"/": links, "/privacy/": ["/login", "/privacy", "/"]}
        self.assertEqual(self.crawl_alpha(pages, 5), ["/", "/b", "/login", "/privacy/", "/jobs"])
        self.assertEqual(self.result.exit_code, 1, self.result.output)

    def test_more_deferred_links_than_budget(self) -> None:
        home = [f"/jobs/{i}" for i in range(20)] + ["/services"]
        self.assertEqual(self.crawl_alpha({"/": home}, 4), ["/", "/services", "/jobs/0", "/jobs/1"])

    def test_discover_false_fetches_no_deferred_links(self) -> None:
        pages = {"/": ["/login", "/services"]}
        self.assertEqual(
            self.crawl_alpha(pages, 5, priority="[/privacy, /a]", discover="false"),
            ["/", "/privacy", "/a"],
        )

    def test_order_without_deferred_links_is_unchanged(self) -> None:
        pages = {"/": ["/b", "/terms", "/c"], "/b": ["/d", "/c"], "/terms": ["/e"], "/c": ["/f"]}
        self.assertEqual(self.crawl_alpha(pages, 6), ["/", "/b", "/terms", "/c", "/d", "/e"])

    # --- CR-348: other versions of the homepage are fetched after ordinary links ---

    def test_service_link_beats_a_language_root_found_before_it(self) -> None:
        home = ["/en", "/index.html", "/us/en/", "/services"]
        self.assertEqual(self.crawl_alpha({"/": home}, 2), ["/", "/services"])

    def test_second_level_service_link_beats_a_language_root(self) -> None:
        pages = {"/": ["/en", "/b"], "/b": ["/services"]}
        self.assertEqual(self.crawl_alpha(pages, 3), ["/", "/b", "/services"])

    def test_services_linked_only_from_a_language_root_are_reached(self) -> None:
        pages = {"/": ["/privacy", "/en"], "/en": ["/en/services", "/en/a"]}
        self.assertEqual(self.crawl_alpha(pages, 4), ["/", "/en", "/en/services", "/en/a"])

    def test_tiers_are_ordinary_then_homepage_versions_then_deferred(self) -> None:
        pages = {"/": ["/login", "/en", "/b", "/privacy", "/sv"], "/b": ["/home", "/c"]}
        self.assertEqual(
            self.crawl_alpha(pages, 20),
            ["/", "/b", "/c", "/en", "/sv", "/home", "/login", "/privacy"],
        )

    def test_links_on_a_homepage_version_follow_the_same_rules(self) -> None:
        pages = {"/": ["/login", "/en", "/sv"], "/en": ["/de", "/en/a"], "/en/a": ["/en/b"]}
        self.assertEqual(
            self.crawl_alpha(pages, 20), ["/", "/en", "/en/a", "/en/b", "/sv", "/de", "/login"]
        )

    def test_homepage_version_found_on_a_deferred_page_is_taken_next(self) -> None:
        pages = {"/": ["/login", "/privacy"], "/login": ["/en"], "/en": ["/en/a"]}
        self.assertEqual(self.crawl_alpha(pages, 20), ["/", "/login", "/en", "/en/a", "/privacy"])

    def test_more_homepage_versions_than_budget(self) -> None:
        home = ["/login", "/en", "/sv", "/da", "/de", "/fr", "/es", "/nl", "/services"]
        self.assertEqual(self.crawl_alpha({"/": home}, 4), ["/", "/services", "/en", "/sv"])

    def test_priority_path_that_looks_like_a_homepage_version_keeps_its_place(self) -> None:
        pages = {"/": ["/b", "/en/", "/sv"]}
        self.assertEqual(self.crawl_alpha(pages, 4, priority="[/en, /a]"), ["/", "/en", "/a", "/b"])

    def test_homepage_version_accounting_counts_failures_and_never_repeats(self) -> None:
        self.state.broken.add("https://alpha.example.com/en")
        self.state.statuses["https://alpha.example.com/sv/"] = 404
        pages = {"/": ["/en", "/en/", "/sv/", "/sv", "/b", "/da", "/de"], "/da": ["/en", "/sv"]}
        self.assertEqual(self.crawl_alpha(pages, 5), ["/", "/b", "/en", "/sv/", "/da"])
        self.assertEqual(self.result.exit_code, 1, self.result.output)

    def test_discover_false_fetches_no_homepage_versions(self) -> None:
        pages = {"/": ["/sv", "/services"]}
        self.assertEqual(
            self.crawl_alpha(pages, 5, priority="[/en, /a]", discover="false"), ["/", "/en", "/a"]
        )

    # --- CR-07: a non-2xx fetch is skipped, writes nothing and is not a failure ---

    def test_non_2xx_priority_path_prints_skipped_and_snapshots_only_homepage(self) -> None:
        (eid,) = self.seed([(SCOPE_ID, "a.example.com")])
        home, missing = "https://a.example.com/", "https://a.example.com/a"
        self.state.statuses[missing] = 404
        scope = self.scope_with_crawl("crawl:\n  max_pages: 2\n  priority_paths: [/a]\n")
        result = self.crawl(scope=scope)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.state.scrapes, [home, missing])
        self.assertEqual(self.snapshots(), [(eid, home)])
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 3, result.stdout)
        self.assertEqual(lines[2], "pages by status: unscreened 1")  # CR-350
        self.assertTrue(lines[0].startswith(f"ok {home} snapshot="), lines[0])
        self.assertEqual(lines[1], f"skipped {missing} status=404")

    def test_crawl_continues_after_non_2xx_to_the_next_url(self) -> None:
        (eid,) = self.seed([(SCOPE_ID, "a.example.com")])
        home, failing, ok = (
            "https://a.example.com/",
            "https://a.example.com/a",
            "https://a.example.com/b",
        )
        self.state.statuses[failing] = 500
        scope = self.scope_with_crawl("crawl:\n  max_pages: 3\n  priority_paths: [/a, /b]\n")
        result = self.crawl(scope=scope)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.state.scrapes, [home, failing, ok])
        self.assertEqual(self.snapshots(), [(eid, home), (eid, ok)])
        self.assertIn(f"skipped {failing} status=500", result.output)
        self.assertIn(f"ok {ok}", result.output)

    def test_500_homepage_is_skipped_without_failing_the_run(self) -> None:
        failing_id, ok_id = self.seed([(SCOPE_ID, "a.example.com"), (SCOPE_ID, "b.example.com")])
        failing, ok = "https://a.example.com/", "https://b.example.com/"
        self.state.statuses[failing] = 500
        result = self.crawl()
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.state.scrapes, [failing, ok])
        self.assertEqual(self.snapshots(), [(ok_id, ok)])
        self.assertIn(f"skipped {failing} status=500", result.output)
        self.assertNotEqual(failing_id, ok_id)

    def test_links_from_a_non_2xx_page_are_not_discovered(self) -> None:
        (eid,) = self.seed([(SCOPE_ID, "alpha.example.com")])
        home, missing, hidden = (
            "https://alpha.example.com/",
            "https://alpha.example.com/missing",
            "https://alpha.example.com/hidden",
        )
        self.page(home, '<a href="/missing">m</a>')
        self.page(missing, '<a href="/hidden">h</a>')
        self.state.statuses[missing] = 404
        scope = self.scope_with_crawl("crawl:\n  max_pages: 5\n  discover_links: true\n")
        result = self.crawl(scope=scope)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.state.scrapes, [home, missing])
        self.assertEqual(self.snapshots(), [(eid, home)])
        self.assertIn(f"skipped {missing} status=404", result.output)
        self.assertNotIn(hidden, self.state.scrapes)

    # --- CR-13: --entity-scheme selects http for loopback fakes; https stays the default ---

    def test_entity_scheme_http_builds_http_homepage_and_priority_paths(self) -> None:
        (eid,) = self.seed([(SCOPE_ID, "a.example.com")])
        scope = self.scope_with_crawl("crawl:\n  max_pages: 2\n  priority_paths: [/about]\n")
        result = self.crawl("--entity-scheme", "http", scope=scope)
        self.assertEqual(result.exit_code, 0, result.output)
        expected = ["http://a.example.com/", "http://a.example.com/about"]
        self.assertEqual(self.state.scrapes, expected)
        self.assertEqual(self.snapshots(), [(eid, expected[0]), (eid, expected[1])])

    def test_entity_scheme_https_matches_the_default(self) -> None:
        self.seed([(SCOPE_ID, "a.example.com")])
        default = self.crawl()
        explicit = self.crawl("--entity-scheme", "https")
        self.assertEqual(default.exit_code, 0, default.output)
        self.assertEqual(explicit.exit_code, 0, explicit.output)
        # RT-01: identical unit input hash, so the explicit run skips the done unit.
        self.assertEqual(self.state.scrapes, ["https://a.example.com/"])
        self.assertEqual(explicit.stdout.splitlines(), ["skipped 1"])

    def test_entity_scheme_unknown_value_exits_2_and_fetches_nothing(self) -> None:
        self.seed([(SCOPE_ID, "a.example.com")])
        result = self.crawl("--entity-scheme", "ftp")
        self.assertEqual(result.exit_code, 2, result.output)
        self.assertEqual(self.state.scrapes, [])

    def test_entity_scheme_with_url_exits_2_naming_the_option(self) -> None:
        self.seed([(SCOPE_ID, "a.example.com")])
        for scheme in ("http", "https"):
            with self.subTest(scheme=scheme):
                result = self.crawl("--url", "https://c.example.com/", "--entity-scheme", scheme)
                self.assertEqual(result.exit_code, 2, result.output)
                self.assertIn("--entity-scheme", result.output)
                self.assertEqual(self.state.scrapes, [])

    def test_http_entity_scheme_discovers_links_on_a_loopback_primary_domain(self) -> None:
        host = f"127.0.0.1:{self.server.server_address[1]}"
        (eid,) = self.seed([(SCOPE_ID, host)])
        home = f"http://{host}/"
        self.page(home, '<a href="/a">a</a><a href="/a/">a slash</a><a href="/b">b</a>')
        scope = self.scope_with_crawl("crawl:\n  max_pages: 4\n  discover_links: true\n")
        result = self.crawl("--entity-scheme", "http", scope=scope)
        self.assertEqual(result.exit_code, 0, result.output)
        expected = [home, f"http://{host}/a", f"http://{host}/b"]
        self.assertEqual(self.state.scrapes, expected)
        self.assertEqual(self.snapshots(), [(eid, url) for url in expected])

    # EQ-02 (210/A1): discovery also accepts the homepage fetch's own final host.

    def test_links_on_the_homepage_final_www_host_are_discovered(self) -> None:
        (eid,) = self.seed([(SCOPE_ID, "example.com")])
        self.state.final_urls["https://example.com/"] = "https://www.example.com/"
        self.page(
            "https://example.com/",
            '<a href="/a">a</a><a href="https://www.example.com/b">b</a>'
            '<a href="https://example.com/c">c</a><a href="/d">d</a>',
        )
        scope = self.scope_with_crawl("crawl:\n  max_pages: 4\n  discover_links: true\n")
        result = self.crawl(scope=scope)
        self.assertEqual(result.exit_code, 0, result.output)
        expected = [
            "https://example.com/",
            "https://www.example.com/a",
            "https://www.example.com/b",
            "https://example.com/c",
        ]
        self.assertEqual(self.state.scrapes, expected)
        self.assertEqual([e for e, _ in self.snapshots()], [eid] * 4)

    def test_only_the_homepage_final_host_is_added(self) -> None:
        self.seed([(SCOPE_ID, "example.com")])
        self.state.final_urls["https://example.com/"] = "https://www.example.com/"
        self.page(
            "https://example.com/",
            '<a href="https://other.invalid/x">x</a><a href="/a">a</a>',
        )
        # An inner page redirecting elsewhere must not widen the accepted hosts.
        self.state.final_urls["https://www.example.com/a"] = "https://shop.example.com/a"
        self.page("https://www.example.com/a", '<a href="https://shop.example.com/s">s</a>')
        scope = self.scope_with_crawl("crawl:\n  max_pages: 5\n  discover_links: true\n")
        result = self.crawl(scope=scope)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.state.scrapes, ["https://example.com/", "https://www.example.com/a"])

    # --- CR-345: the bare and www names of the primary domain are one host ---

    def crawl_site(
        self,
        domain: str,
        pages: dict[str, list[str]],
        max_pages: int,
        *,
        priority: str = "[]",
        discover: str = "true",
        scheme: str = "https",
    ) -> list[str]:
        """Crawl one entity whose ``pages`` map URL -> linked hrefs; return the URLs fetched."""
        self.seed([(SCOPE_ID, domain)])
        for url, hrefs in pages.items():
            self.page(url, "".join(f'<a href="{href}">x</a>' for href in hrefs))
        scope = self.scope_with_crawl(
            f"crawl:\n  max_pages: {max_pages}\n  priority_paths: {priority}\n"
            f"  discover_links: {discover}\n"
        )
        self.result = self.crawl("--entity-scheme", scheme, scope=scope)
        return list(self.state.scrapes)

    def test_www_links_are_discovered_without_a_homepage_redirect(self) -> None:
        # Replaces the EQ-02 test that asserted the opposite rule.
        home, www = "https://example.com/", "https://www.example.com"
        pages = {home: [f"{www}/w", "/a"], f"{www}/w": ["/deep"]}
        self.assertEqual(
            self.crawl_site("example.com", pages, 9),
            [home, f"{www}/w", "https://example.com/a", f"{www}/deep"],
        )
        self.assertEqual(self.result.exit_code, 0, self.result.output)

    def test_bare_links_are_discovered_for_a_www_primary_domain(self) -> None:
        home = "https://www.example.com/"
        self.assertEqual(
            self.crawl_site("www.example.com", {home: ["https://example.com/a", "/b", "/a"]}, 9),
            [home, "https://example.com/a", "https://www.example.com/b"],
        )

    def test_bare_links_after_a_redirect_to_www_are_fetched_once(self) -> None:
        home = "https://example.com/"
        self.state.final_urls[home] = "https://www.example.com/"
        links = ["https://example.com/a", "/a", "/b", "https://example.com/b/"]
        self.assertEqual(
            self.crawl_site("example.com", {home: links}, 9),
            [home, "https://example.com/a", "https://www.example.com/b"],
        )

    def test_homepage_and_priority_paths_are_not_refetched_under_the_other_name(self) -> None:
        home, www = "https://example.com/", "https://www.example.com"
        links = [www, f"{www}/", f"{www}/about/", f"http://{www[8:]}/about", f"{www}/b"]
        self.assertEqual(
            self.crawl_site("example.com", {home: links}, 9, priority="[/about]"),
            [home, "https://example.com/about", f"{www}/b"],
        )

    def test_deferred_links_under_both_names_are_fetched_once_and_last(self) -> None:
        home, www = "https://example.com/", "https://www.example.com"
        links = [f"{www}/login", "/login", "/privacy", f"{www}/privacy", f"{www}/b"]
        self.assertEqual(
            self.crawl_site("example.com", {home: links}, 9),
            [home, f"{www}/b", f"{www}/login", "https://example.com/privacy"],
        )

    def test_homepage_versions_under_both_names_are_fetched_once_and_after_others(self) -> None:
        home, www = "https://example.com/", "https://www.example.com"
        self.state.broken.add(f"{www}/en")
        links = [f"{www}/en", "/en/", "/sv", f"{www}/sv", f"{www}/", f"{www}/b", "/login"]
        self.assertEqual(
            self.crawl_site("example.com", {home: links}, 9),
            [home, f"{www}/b", f"{www}/en", "https://example.com/sv", "https://example.com/login"],
        )

    def test_root_of_another_final_host_is_a_homepage_version(self) -> None:
        home = "https://example.com/"
        self.state.final_urls[home] = "https://other.invalid/start"
        self.assertEqual(
            self.crawl_site("example.com", {home: ["/", "/a"]}, 9),
            [home, "https://other.invalid/a", "https://other.invalid/"],
        )

    def test_both_names_use_one_unit_of_budget_even_when_the_fetch_fails(self) -> None:
        home, www = "https://example.com/", "https://www.example.com"
        self.state.broken.add(f"{www}/a")
        links = [f"{www}/a", "/a", "/b", f"{www}/b", "/c", "/d"]
        self.assertEqual(
            self.crawl_site("example.com", {home: links}, 4),
            [home, f"{www}/a", "https://example.com/b", "https://example.com/c"],
        )
        self.assertEqual(self.result.exit_code, 1, self.result.output)

    def test_other_subdomains_and_lookalike_hosts_are_rejected(self) -> None:
        home = "https://example.com/"
        hosts = (
            "shop.example.com",
            "www.shop.example.com",
            "www.www.example.com",
            "www2.example.com",
            "wwwexample.com",
            "www.example.com.invalid",
        )
        links = [f"https://{host}/x" for host in hosts] + ["/a"]
        self.assertEqual(
            self.crawl_site("example.com", {home: links}, 20), [home, "https://example.com/a"]
        )

    def test_redirect_to_another_domain_does_not_add_its_counterpart(self) -> None:
        home = "https://example.com/"
        self.state.final_urls[home] = "https://other.invalid/"
        links = ["https://www.other.invalid/x", "/a", "https://www.example.com/b"]
        self.assertEqual(
            self.crawl_site("example.com", {home: links}, 9),
            [home, "https://other.invalid/a", "https://www.example.com/b"],
        )

    def test_primary_domain_with_a_port_accepts_both_names_on_that_port_only(self) -> None:
        home, www = "http://example.com:8080/", "http://www.example.com:8080"
        links = [f"{www}/a", "/a", "http://www.example.com:8081/b", "http://www.example.com/c"]
        self.assertEqual(
            self.crawl_site("example.com:8080", {home: links}, 9, scheme="http"),
            [home, f"{www}/a"],
        )

    def test_ip_address_and_localhost_primary_domains_still_crawl(self) -> None:
        for host in ("192.0.2.1", "localhost", "localhost:8080"):
            with self.subTest(host=host):
                self.state.scrapes.clear()
                home = f"http://{host}/"
                self.seed([(SCOPE_ID, host)])
                self.page(home, '<a href="/a">a</a><a href="/a/">a</a>')
                scope = self.scope_with_crawl("crawl:\n  max_pages: 4\n  discover_links: true\n")
                result = self.crawl("--entity-scheme", "http", scope=scope)
                self.assertEqual(result.exit_code, 0, result.output)
                self.assertEqual(self.state.scrapes, [home, f"http://{host}/a"])

    def test_discover_false_ignores_links_on_the_www_name(self) -> None:
        home = "https://example.com/"
        self.assertEqual(
            self.crawl_site(
                "example.com",
                {home: ["https://www.example.com/w"]},
                9,
                priority="[/a, /b]",
                discover="false",
            ),
            [home, "https://example.com/a", "https://example.com/b"],
        )

    def test_robots_are_checked_on_the_host_actually_fetched(self) -> None:
        home = "https://example.com/"
        asked: list[str] = []

        def robots(url: str, **_: object) -> tuple[int, bytes]:
            host = urlsplit(url).hostname or ""
            asked.append(host)
            return 200, ROBOTS_DISALLOW_ALL if host == "www.example.com" else b""

        with mock.patch.object(cli, "get_robots", robots):
            fetched = self.crawl_site("example.com", {home: ["https://www.example.com/w", "/a"]}, 9)
        self.assertEqual(fetched, [home, "https://example.com/a"])
        self.assertEqual(asked, ["example.com", "www.example.com"])
        self.assertIn("skipped https://www.example.com/w robots", self.result.output)

    # RT-01 (133/A1): each entity is one StageRunner unit of the crawl run row.

    def crawl_units(self) -> dict[str, tuple[str, int, int]]:
        """``unit_key -> (status, attempts, run_id)`` for stage ``crawl``."""
        engine = sa.create_engine(f"sqlite+pysqlite:///{self.db}")
        try:
            with Session(engine) as session:
                return {
                    u.unit_key: (u.status, u.attempts, u.run_id)
                    for u in session.scalars(sa.select(WorkUnit).where(WorkUnit.stage == "crawl"))
                }
        finally:
            engine.dispose()

    def all_unit_count(self) -> int:
        engine = sa.create_engine(f"sqlite+pysqlite:///{self.db}")
        try:
            create = sa.inspect(engine).has_table("work_unit")
            if not create:
                return 0
            with Session(engine) as session:
                return len(list(session.scalars(sa.select(WorkUnit))))
        finally:
            engine.dispose()

    def test_first_run_one_run_row_two_done_units_same_output(self) -> None:
        a_id, b_id = self.seed([(SCOPE_ID, "a.example.com"), (SCOPE_ID, "b.example.com")])
        result = self.crawl()
        self.assertEqual(result.exit_code, 0, result.output)
        runs = self.crawl_run_ids()
        self.assertEqual(len(runs), 1)
        self.assertEqual(
            self.crawl_units(), {str(a_id): (DONE, 1, runs[0]), str(b_id): (DONE, 1, runs[0])}
        )
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 3, result.stdout)
        self.assertEqual(lines[2], "pages by status: unscreened 2")  # CR-350
        self.assertTrue(lines[0].startswith("ok https://a.example.com/ snapshot="))
        self.assertTrue(lines[1].startswith("ok https://b.example.com/ snapshot="))

    def test_rerun_unchanged_fetches_nothing_and_prints_skipped(self) -> None:
        self.seed([(SCOPE_ID, "a.example.com"), (SCOPE_ID, "b.example.com")])
        self.assertEqual(self.crawl().exit_code, 0)
        self.state.scrapes.clear()
        result = self.crawl()
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.state.scrapes, [])
        self.assertEqual(result.stdout.splitlines(), ["skipped 2"])
        self.assertEqual(len(self.crawl_run_ids()), 2)

    def test_changed_policy_reruns_both_units(self) -> None:
        self.seed([(SCOPE_ID, "a.example.com"), (SCOPE_ID, "b.example.com")])
        self.assertEqual(self.crawl().exit_code, 0)
        self.state.scrapes.clear()
        scope = self.scope_with_crawl("crawl:\n  max_pages: 2\n  priority_paths: [/about]\n")
        result = self.crawl(scope=scope)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(len(self.state.scrapes), 4)
        self.assertNotIn("skipped 2", result.stdout)

    def test_changed_scheme_reruns_both_units(self) -> None:
        self.seed([(SCOPE_ID, "a.example.com"), (SCOPE_ID, "b.example.com")])
        self.assertEqual(self.crawl().exit_code, 0)
        self.state.scrapes.clear()
        result = self.crawl("--entity-scheme", "http")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.state.scrapes, ["http://a.example.com/", "http://b.example.com/"])

    def test_failed_entity_unit_failed_other_done_and_rerun_retries_only_it(self) -> None:
        broken_id, ok_id = self.seed(
            [(SCOPE_ID, "broken.example.com"), (SCOPE_ID, "a.example.com")]
        )
        result = self.crawl()
        self.assertEqual(result.exit_code, 1, result.output)
        units = self.crawl_units()
        self.assertEqual(units[str(broken_id)][0], FAILED)
        self.assertEqual(units[str(ok_id)][0], DONE)
        engine = sa.create_engine(f"sqlite+pysqlite:///{self.db}")
        try:
            with Session(engine) as session:
                self.assertEqual(session.get(Run, self.crawl_run_ids()[0]).status, FAILED)
        finally:
            engine.dispose()
        self.state.scrapes.clear()
        result = self.crawl()
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertEqual(self.state.scrapes, ["https://broken.example.com/"])
        self.assertEqual(result.stdout.splitlines()[-1], "skipped 1")
        self.assertEqual(self.crawl_units()[str(broken_id)][:2], (FAILED, 2))

    def test_robots_skip_is_not_a_failed_unit(self) -> None:
        (eid,) = self.seed([(SCOPE_ID, "blocked.example.com")])
        result = self.crawl()
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.crawl_units()[str(eid)][0], DONE)

    def test_dry_run_and_url_mode_create_no_work_units(self) -> None:
        self.seed([(SCOPE_ID, "a.example.com")])
        self.assertEqual(self.crawl("--dry-run").exit_code, 0)
        self.assertEqual(self.all_unit_count(), 0)
        result = self.crawl("--url", "https://a.example.com/")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.all_unit_count(), 0)


if __name__ == "__main__":
    unittest.main()
