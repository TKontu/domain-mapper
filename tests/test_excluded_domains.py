"""SITE-707: domains a pack excludes are asked by no fetch path and are no new candidates; pages
stored from them are used (SITE-721)."""

from __future__ import annotations

import json
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
import yaml
from adapters.crawl_policy import (
    ExcludedDomains,
    ExcludingFetcher,
    RobotsPolicy,
    SiteExcludedError,
)
from adapters.fetcher import FetchResult
from adapters.search import SearchResult
from typer.testing import CliRunner

from app import cli, dossier_sources
from app.dossier_sources import LiveWeb, page_from_body
from core.candidate_store import Candidate
from core.chunk_store import ChunkRow
from core.dossier import DossierPrice
from core.entity_store import Entity, EntityRef
from core.runs import create_all
from core.scope_pack import ScopePackError, load_scope_pack
from core.snapshot_store import SnapshotRow
from tests.test_named_judges import _env

EXAMPLE = Path(__file__).resolve().parent.parent / "scopes" / "_example"
ENTRY = {"domain": "example.org", "reason": "site terms bar collection", "since": "2026-01-31"}
WHEN = datetime(2026, 1, 1, tzinfo=UTC)
HTML = b"<html><body><h1>Guide</h1><p>Widgets here.</p></body></html>"


def pack(tmp_path: Path, entries: object = (ENTRY,), **crawl: object) -> Path:
    root = tmp_path / "pack"
    shutil.copytree(EXAMPLE, root)
    path = root / "scope.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["excluded_domains"] = list(entries) if isinstance(entries, tuple) else entries
    data["crawl"] = crawl
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return root


# --- pack field and matching ------------------------------------------------------------------


def test_pack_field_is_optional_and_loaded(tmp_path: Path) -> None:
    (entry,) = load_scope_pack(pack(tmp_path)).scope.excluded_domains
    assert (entry.domain, entry.reason, entry.since.isoformat()) == tuple(ENTRY.values())
    data = yaml.safe_load((EXAMPLE / "scope.yaml").read_text(encoding="utf-8"))
    data.pop("excluded_domains", None)
    shutil.copytree(EXAMPLE, tmp_path / "plain")
    (tmp_path / "plain" / "scope.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    assert load_scope_pack(tmp_path / "plain").scope.excluded_domains == []


@pytest.mark.parametrize(
    "entries",
    [
        ({**ENTRY, "domain": "https://example.org/"},),
        ({**ENTRY, "domain": "org"},),
        ({**ENTRY, "domain": "www.example.org"},),
        ({**ENTRY, "domain": "*.example.org"},),
        ({**ENTRY, "domain": "192.0.2.1"},),
        ({**ENTRY, "domain": ""},),
        ({**ENTRY, "reason": " "},),
        ({**ENTRY, "since": "soon"},),
        ({"domain": "example.org", "reason": "x"},),
        (ENTRY, {**ENTRY, "domain": "EXAMPLE.org."}),
    ],
)
def test_pack_field_is_validated(tmp_path: Path, entries: object) -> None:
    with pytest.raises(ScopePackError) as caught:
        load_scope_pack(pack(tmp_path, entries))
    assert caught.value.file == "scope.yaml"


@pytest.mark.parametrize(
    ("url", "hit"),
    [
        ("https://example.org/a", True),
        ("http://WWW.Example.ORG:8080/a", True),
        ("https://a.b.example.org./a", True),
        ("https://user@example.org/a", True),
        ("https://ex%61mple.org/a", True),
        ("example.org/a", True),
        ("//example.org/a", True),
        ("example.org", True),
        ("https://notexample.org/a", False),
        ("https://example.org.test/a", False),
        ("https://other.test/?u=https://example.org/", False),
        ("https://example.org@other.test/", False),
        ("", False),
        ("https://[bad", False),
    ],
)
def test_match_is_on_whole_labels(url: str, hit: bool) -> None:
    excluded = ExcludedDomains(["example.org"])
    assert excluded.matches(url) is hit
    assert excluded.refused == 0  # matching alone counts nothing
    assert excluded.refuse(url) is hit and excluded.refuse(url) is hit
    assert excluded.refused == int(hit)  # one address, however often it is asked


def test_international_domain_matches_both_spellings() -> None:
    for declared in ("bücher.test", "xn--bcher-kva.test"):
        excluded = ExcludedDomains([declared])
        assert excluded.matches("https://www.bücher.test/")
        assert excluded.matches("https://xn--bcher-kva.test/")


# --- robots and the fetcher -------------------------------------------------------------------


def test_robots_policy_never_asks_an_excluded_host() -> None:
    asked: list[str] = []

    def fetch(url: str) -> tuple[int, bytes, str | None]:
        asked.append(url)
        if "start.test" in url:
            return 301, b"", "https://www.example.org/robots.txt"
        return 404, b"", None

    policy = RobotsPolicy(fetch, "ua", excluded=ExcludedDomains(["example.org"]))
    assert not policy.allowed("https://example.org/a")
    assert policy.crawl_delay("https://example.org/a") is None
    assert asked == []
    assert not policy.allowed("https://start.test/a")  # its robots.txt lives on an excluded host
    assert asked == ["https://start.test/robots.txt"]
    assert policy.allowed("https://notexample.org/a")


class _Fetcher:
    def __init__(self, final: dict[str, str] | None = None) -> None:
        self.final = final or {}
        self.asked: list[str] = []

    def fetch(self, url: str, *, render_js: bool = False) -> FetchResult:
        self.asked.append(url)
        return FetchResult(self.final.get(url, url), 200, "text/html", HTML)


def test_fetcher_refuses_address_and_redirect_target() -> None:
    inner = _Fetcher({"https://ok.test/r": "https://www.example.org/r"})
    excluded = ExcludedDomains(["example.org"])
    fetcher = ExcludingFetcher(inner, excluded)
    with pytest.raises(SiteExcludedError):
        fetcher.fetch("https://example.org/a")
    assert inner.asked == []
    with pytest.raises(SiteExcludedError):
        fetcher.fetch("https://ok.test/r")
    assert fetcher.fetch("https://ok.test/a").status == 200
    assert excluded.refused == 2


# --- crawl ------------------------------------------------------------------------------------


class World:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.fetcher = _Fetcher()
        self.robots: list[str] = []
        for name in [k for k in os.environ if k.startswith("DM_")]:
            monkeypatch.delenv(name)
        self.url = f"sqlite:///{tmp_path}/dm.sqlite"
        monkeypatch.setenv("DM_DATABASE_URL", self.url)
        monkeypatch.setenv("RAW_STORE_DIR", str(tmp_path / "raw"))
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(cli, "CRAWL_MIN_INTERVAL_S", 0.0)
        monkeypatch.setattr(cli, "_make_fetcher", lambda: self.fetcher)
        monkeypatch.setattr(cli, "get_robots", self.get_robots)
        self.engine = sa.create_engine(self.url)
        create_all(self.engine)

    def get_robots(self, url: str, **_: object) -> tuple[int, bytes, str | None]:
        self.robots.append(url)
        return 404, b"", None

    def add(self, *rows: object) -> None:
        with sa.orm.Session(self.engine) as session, session.begin():
            session.add_all(rows)

    def urls(self, table: type) -> list[str]:
        with sa.orm.Session(self.engine) as session:
            return list(session.scalars(sa.select(table.url).order_by(table.id)))

    def run(self, *args: str, code: int = 0):  # noqa: ANN201
        result = CliRunner().invoke(cli.app, list(args))
        assert result.exit_code == code, (result.output, result.exception)
        return result


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(tmp_path, monkeypatch)


def entity(i: int, domain: str) -> Entity:
    return Entity(id=i, scope_id="example", name=f"E{i}", primary_domain=domain, status="in_scope")


def test_crawl_urls_skips_and_counts(world: World, tmp_path: Path) -> None:
    world.fetcher.final["https://ok.test/r"] = "https://example.org/r"
    result = world.run(
        "crawl", "--page-service", "offline fake", "--scope", str(pack(tmp_path)),
        "--url", "https://example.org/a", "--url", "https://ok.test/r",
        "--url", "https://notexample.org/a",
    )  # fmt: skip
    assert world.fetcher.asked == ["https://ok.test/r", "https://notexample.org/a"]
    assert world.robots == ["https://ok.test/robots.txt", "https://notexample.org/robots.txt"]
    assert world.urls(SnapshotRow) == ["https://notexample.org/a"]
    assert len([p for p in (tmp_path / "raw").rglob("*") if p.is_file()]) == 1
    assert "skipped https://example.org/a excluded" in result.stdout
    assert "excluded domains: 2 address(es) not used" in result.stderr


def test_crawl_entities_leaves_out_the_excluded_one(world: World, tmp_path: Path) -> None:
    world.add(entity(1, "www.example.org"), entity(2, "ok.test"))
    result = world.run("crawl", "--page-service", "offline fake", "--scope", str(pack(tmp_path, max_pages=1)))
    assert world.fetcher.asked == ["https://ok.test/"]
    assert "excluded domains: 1 address(es) not used" in result.stderr
    with world.engine.connect() as conn:  # no unit: lifting the exclusion crawls it
        keys = conn.execute(sa.text("SELECT unit_key FROM work_unit")).scalars().all()
    assert keys == ["2"]


def test_crawl_document_redirect_to_excluded_host(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    accepted: list[bool] = []

    class Documents(_Fetcher):
        def __init__(self, *, accept_redirect, **_: object) -> None:  # noqa: ANN001
            super().__init__()
            self.accept = accept_redirect

        def fetch(self, url: str, *, render_js: bool = False) -> FetchResult:
            accepted.append(self.accept("https://docs.example.org/x.pdf"))
            raise cli.DocumentSkippedError("redirect_refused")

    page = FetchResult("https://ok.test/", 200, "text/html", b'<a href="/x.pdf">x</a>')
    monkeypatch.setattr(world.fetcher, "fetch", lambda url, render_js=False: page)
    monkeypatch.setattr(cli, "DocumentFetcher", Documents)
    monkeypatch.setattr(cli, "_make_document_parser", lambda: None)
    monkeypatch.setattr(cli, "is_on_host", lambda url, hosts: True)  # only the exclusion is left
    world.add(entity(1, "ok.test"))
    world.run("crawl", "--page-service", "offline fake", "--scope", str(pack(tmp_path, max_pages=1, max_documents=1)))
    assert accepted == [False]
    assert not any("example.org" in u for u in world.robots)


# --- discovery --------------------------------------------------------------------------------


def test_web_search_leaves_out_excluded(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = [
        SearchResult(query="q", backend="b", url="https://www.example.org/a", title="A", snippet="", rank=1),
        SearchResult(query="q", backend="b", url="https://ok.test/a", title="B", snippet="", rank=2),
    ]

    class Search:
        def search_counted(self, query: object):  # noqa: ANN201
            return found, 2

    monkeypatch.setattr(cli.SearxngSearch, "from_env", classmethod(lambda cls: Search()))
    result = world.run(
        "web-search", "--scope", str(pack(tmp_path)), "--query", "q", "--save"
    )  # fmt: skip
    assert world.urls(Candidate) == ["https://ok.test/a"]
    assert "example.org" not in result.stdout
    assert "excluded domains: 1 address(es) not used" in result.stderr


def test_recall_leaves_out_excluded(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [
        cli.NewCandidate(name=n, url=u, channel="llm_recall", query=None, found_at=WHEN)
        for n, u in (("A", "https://example.org/"), ("B", "https://ok.test/"))
    ]
    monkeypatch.setattr(cli, "_make_recall_llm", lambda *a, **k: object())
    monkeypatch.setattr(cli, "recall_candidates", lambda *a, **k: rows)
    result = world.run(
        "recall", "--scope", str(pack(tmp_path)), "--segment", "agency", "--country", "XA",
        "--save",
    )  # fmt: skip
    assert world.urls(Candidate) == ["https://ok.test/"]
    assert "example.org" not in result.stdout
    assert "excluded domains: 1 address(es) not used" in result.stderr


def test_candidates_load_leaves_out_excluded(world: World, tmp_path: Path) -> None:
    listed = tmp_path / "list.txt"
    listed.write_text("A\thttps://example.org/\nB\thttps://ok.test/\n", encoding="utf-8")
    args = ["candidates-load", "--list", str(listed), "--apply"]
    result = world.run(*args, "--scope", str(pack(tmp_path)))
    assert world.urls(Candidate) == ["https://ok.test/"]
    assert "excluded domains: 1 address(es) not used" in result.stderr


# --- dossier-sources and dossier-extract ------------------------------------------------------


def _live(excluded: ExcludedDomains, asked: list[str]) -> LiveWeb:
    def get_bytes(url: str, limit: int) -> tuple[int, bytes]:
        asked.append(url)
        if url.endswith("/robots.txt"):
            return 200, b"Sitemap: https://maps.example.org/s.xml\nSitemap: https://ok.test/s.xml\n"
        return 200, (
            b"<urlset><url><loc>https://ok.test/a</loc></url>"
            b"<url><loc>https://ok.test/moved</loc></url></urlset>"
        )

    final = {"https://ok.test/moved": "https://example.org/moved"}

    def html(url: str) -> dossier_sources.Page:
        result = ExcludingFetcher(_Fetcher(final), excluded).fetch(url)
        asked.append(url)
        return page_from_body(result.final_url, HTML, "Widgets here for " + url, "html")

    return LiveWeb(
        user_agent="ua", wait=lambda u: None, set_interval=lambda h, s: None,
        get_bytes=get_bytes, fetch_html=html, fetch_pdf=html, echo=lambda s: None,
        excluded=excluded,
    )  # fmt: skip


def test_live_web_obeys_exclusion() -> None:
    asked: list[str] = []
    excluded = ExcludedDomains(["example.org"])
    web = _live(excluded, asked)
    assert web.sitemaps(EntityRef(1, "example.org", "E", "in_scope")) == []
    assert web.page("https://www.example.org/a") is None
    assert web.get("https://example.org/sitemap.xml") is None
    assert asked == [] and excluded.refused == 3


def test_dossier_sources_stored_sitemap_and_redirect(world: World, tmp_path: Path) -> None:
    snapshots = []
    for i, url in enumerate(("https://example.org/old", "https://ok.test/old"), start=1):
        snapshots.append(
            SnapshotRow(
                id=i, entity_id=1, url=url, final_url=url, content_type="text/html",
                sha256="0" * 64, fetched_at=WHEN, source_kind="web",
            )
        )  # fmt: skip
        snapshots.append(
            ChunkRow(
                snapshot_id=i, seq=0, text=f"Stored words number {i}.", heading_path=[],
                char_start=0, char_end=22,
            )
        )  # fmt: skip
    world.add(entity(1, "ok.test"), *snapshots)
    asked: list[str] = []
    excluded = ExcludedDomains(["example.org"])
    cli.run_dossier_sources(
        pack(tmp_path), tmp_path / "out", status="in_scope", page_cap=10, live=True,
        price=DossierPrice("m", 1, 1, "t"), input_cap=1000, output_tokens=1, prompt_overhead=1,
        web=_live(excluded, asked),
    )  # fmt: skip
    lines = (tmp_path / "out" / "1" / "pages.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["url"] for x in lines] == [
        "https://ok.test/old", "https://example.org/old", "https://ok.test/a",
    ]  # fmt: skip
    assert asked and not any("example.org" in u for u in asked)
    bundle = (tmp_path / "out" / "1" / "bundle.md").read_text(encoding="utf-8")
    assert "Stored words number 1." in bundle and "example.org/moved" not in bundle


def test_live_dossier_web_is_built_with_the_exclusion(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}

    def capped(url: str, *, accept_redirect, **_: object) -> tuple[int, bytes]:  # noqa: ANN001
        seen["ok"] = accept_redirect("https://ok.test/s.xml")
        seen["excluded"] = accept_redirect("https://example.org/s.xml")
        return 200, b""

    monkeypatch.setattr(cli, "get_capped", capped)
    world.fetcher.final["https://ok.test/r"] = "https://example.org/r"
    web = cli._live_dossier_web(ExcludedDomains(["example.org"]), "offline fake")
    assert web.get("https://ok.test/s.xml") == b""
    assert seen == {"ok": True, "excluded": False}
    assert web.page("https://ok.test/r") is None
    assert web.page("https://ok.test/a") is not None


def test_dossier_extract_uses_excluded_bundle_pages(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _env(
        monkeypatch, DM_EXTRACTOR_MODEL="deepseek/deepseek-v4-flash",
        DM_JUDGE_MODEL="kimi/kimi-k2", DM_DATABASE_URL=world.url,
    )  # fmt: skip
    bundles = tmp_path / "bundles"
    for eid, urls in ((1, ["https://example.org/a", "https://ok.test/a"]), (2, ["example.org/b"])):
        (bundles / str(eid)).mkdir(parents=True)
        rows = [{"url": u, "text": f"Words of {u}", "sha256": "s"} for u in urls]
        (bundles / str(eid) / "pages.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8"
        )
    ran: dict[int, list[str]] = {}

    def run_entity(entity_id, pages, **_):  # noqa: ANN001, ANN202
        ran[entity_id] = [p.url for p in pages]
        return cli.dossier_extract_mod.EntityOutcome(entity_id)

    monkeypatch.setattr(cli, "_make_dossier_llm", lambda *a, **k: object())
    monkeypatch.setattr(cli.dossier_extract_mod, "run_entity", run_entity)
    args = [
        "dossier-extract", "--scope", str(pack(tmp_path)), "--bundles", str(bundles),
        "--out", str(tmp_path / "out"),
    ]  # fmt: skip
    result = world.run(*args)
    both = ["https://example.org/a", "https://ok.test/a"]
    assert ran == {1: both, 2: ["example.org/b"]}
    assert "excluded" not in result.stderr
    ran.clear()
    world.run(*args, "--resume")  # an outcome of the same pages is kept
    assert ran == {}
    # one that was made without the excluded page has another digest and is made again
    log = tmp_path / "out" / "outcomes.jsonl"
    load = cli.dossier_extract_mod.load_bundle
    digest = cli.dossier_extract_mod.bundle_digest
    pages = load(bundles / "1")
    text = log.read_text(encoding="utf-8")
    assert digest(pages) in text
    log.write_text(text.replace(digest(pages), digest(pages[1:])), encoding="utf-8")
    world.run(*args, "--resume")
    assert ran == {1: both}
