"""CRAWL-719: a site that refuses is asked nothing more in the run; ``no_crawl_domains`` never."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
import yaml

from adapters import ch_api, scb_api, ytj_api
from adapters.crawl_policy import (
    ExcludedDomains,
    ExcludingFetcher,
    FetchBarred,
    RefusalFetcher,
    RefusedHosts,
    RobotsPolicy,
    SiteExcludedError,
    SiteRefusedError,
    challenge_mark,
    refusal,
)
from adapters.fetcher import FetchError, FetchResult, TransientFetchError
from adapters.firecrawl import FirecrawlFetcher
from app import cli
from core.chunk_store import ChunkRow
from core.dossier import DossierPrice
from core.scope_pack import ScopePackError, load_scope_pack
from core.snapshot_store import SnapshotRow
from tests.test_excluded_domains import ENTRY, EXAMPLE, World, entity

WHEN = datetime(2026, 1, 1, tzinfo=UTC)
PAGE = b"<html><body><h1>Guide</h1><p>Widgets here.</p></body></html>"
CHALLENGE = (
    b"<!DOCTYPE html><html><head><title>Just a moment...</title></head><body>"
    b"<noscript>Enable JavaScript and cookies to continue</noscript>"
    b"<script>(function(){window._cf_chl_opt = {cvId: '3'};})();</script></body></html>"
)
CHALLENGES = {
    "cloudflare": CHALLENGE,
    "aws-waf": b"<html><head><script>window.gokuProps = {'key':'a'};</script></head></html>",
    "sucuri": b"<html><script>var s={},u,c,sucuri_cloudproxy_js='';S='x';</script></html>",
    "imperva": b'<html><body><iframe id="main-iframe" src="/_Incapsula_Resource?a=1">'
    b"Request unsuccessful. Incapsula incident ID: 1</iframe></body></html>",
    "datadome": b"<html><body><script>var dd={'rt':'c'}</script>"
    b'<script src="https://ct.captcha-delivery.com/c.js"></script></body></html>',
    "siteground": b'<html><head><meta http-equiv="refresh" '
    b'content="0;/.well-known/sgcaptcha/?r=%2F"></meta></head></html>',
}


def answer(url: str, status: int = 200, body: bytes = PAGE) -> FetchResult:
    return FetchResult(url, status, "text/html", body)


def pack(tmp_path: Path, no_crawl: object = (), excluded: object = (), **crawl: object) -> Path:
    root = tmp_path / "pack"
    shutil.rmtree(root, ignore_errors=True)
    shutil.copytree(EXAMPLE, root)
    path = root / "scope.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["excluded_domains"] = list(excluded)  # type: ignore[call-overload]
    data.pop("no_crawl_domains", None)
    if no_crawl:
        data["no_crawl_domains"] = list(no_crawl)  # type: ignore[call-overload]
    data["crawl"] = crawl
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return root


# --- what is a refusal --------------------------------------------------------------------------


@pytest.mark.parametrize("service", CHALLENGES)
def test_challenge_pages_are_recognised(service: str) -> None:
    assert challenge_mark(CHALLENGES[service]) == service
    assert refusal(200, CHALLENGES[service]) == f"challenge={service}"
    assert refusal(503, CHALLENGES[service]) == f"challenge={service}"


@pytest.mark.parametrize(
    "body",
    [
        PAGE,
        b"",
        # the words, in the title and in the text
        b"<title>Just a moment...</title><p>Checking your browser. Enable JavaScript and cookies to"
        b" continue. Solve the captcha. Access denied, 403. Incapsula incident ID: 7</p>",
        # code shown as text, not run
        b"<pre>window._cf_chl_opt = {}; window.gokuProps = {}; sucuri_cloudproxy_js=''</pre>",
        b"<pre>&lt;iframe src=/_Incapsula_Resource?a&gt;</pre>",
        # what the same services add to ordinary pages
        b"<p>Short.</p><script src='/cdn-cgi/challenge-platform/scripts/jsd/main.js'></script>",
        b"<p>Short.</p><script src='/_Incapsula_Resource?SWJIYLWA=1'></script>",
        b"<p>Short.</p><script src='https://js.datadome.co/tags.js'></script>",
        # the mark itself on a page with real text
        CHALLENGE.replace(b"</body>", b"<p>" + b"Widgets are tested here. " * 60 + b"</p></body>"),
    ],
)  # fmt: skip
def test_ordinary_pages_are_not_challenges(body: bytes) -> None:
    assert challenge_mark(body) is None


def test_only_403_and_429_refuse_by_status() -> None:
    assert [s for s in range(200, 600) if refusal(s)] == [403, 429]


def test_www_is_the_same_host_and_a_subdomain_is_not() -> None:
    refused = RefusedHosts()
    refused.end("https://www.Ok.test:8443/a", "status=403")
    refused.end("https://ok.test/b", "status=429")  # the first reason stays
    assert refused.reason("http://ok.test/c") == "status=403"
    assert refused.reason("https://shop.ok.test/") is None
    assert refused.reason("https://notok.test/") is None
    assert refused.not_asked == 0
    assert refused.leave_out("https://ok.test/") and not refused.leave_out("https://b.test/")
    assert (refused.not_asked, refused.reasons()) == (1, {"status=403": 1})


# --- robots.txt ---------------------------------------------------------------------------------


@pytest.mark.parametrize("status", [403, 429])
def test_robots_refusal_ends_the_host_only_with_a_tracker(status: int) -> None:
    asked: list[str] = []

    def fetch(url: str) -> tuple[int, bytes, str | None]:
        asked.append(url)
        if "from.test" in url:
            return 301, b"", "https://ok.test/robots.txt"
        return status, b"", None

    assert RobotsPolicy(fetch, "ua").allowed("https://ok.test/a")  # RFC 9309, as before
    asked.clear()
    refused = RefusedHosts()
    policy = RobotsPolicy(fetch, "ua", refused=refused)
    assert not policy.allowed("https://ok.test/a")
    assert not policy.allowed("http://www.ok.test/a")  # another origin of the same host
    assert asked == ["https://ok.test/robots.txt"]
    assert refused.reason("https://ok.test/") == f"robots.txt status={status}"
    assert not policy.allowed("https://from.test/a")  # its robots.txt lives on the ended host
    assert asked[1:] == ["https://from.test/robots.txt"]
    assert refused.reason("https://from.test/") is None


# --- crawl --------------------------------------------------------------------------------------


class Site:
    """Direct fetcher fake: answers per URL, following redirects through ``accept_redirect``."""

    def __init__(self, answers: dict[str, object]) -> None:
        self.answers = answers
        self.asked: list[str] = []

    def client(self, *, accept_redirect, **_: object):  # noqa: ANN001, ANN201
        site = self

        class Client:
            def fetch(self, url: str, *, render_js: bool = False) -> FetchResult:
                while True:
                    site.asked.append(url)
                    found = site.answers.get(url, PAGE)
                    if isinstance(found, int):
                        return answer(url, found, b"")
                    if isinstance(found, bytes):
                        return answer(url, 200, found)
                    if not accept_redirect(found):
                        raise cli.DocumentSkippedError("redirect_refused")
                    url = str(found)

        return Client()


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.setattr(cli, "_make_document_parser", lambda: None)
    return World(tmp_path, monkeypatch)


def install(monkeypatch: pytest.MonkeyPatch, answers: dict[str, object]) -> Site:
    site = Site(answers)
    monkeypatch.setattr(cli, "PageFetcher", site.client)
    monkeypatch.setattr(cli, "DocumentFetcher", site.client)
    return site


def crawl_urls(world: World, root: Path, *urls: str, code: int = 0):  # noqa: ANN201
    flags = [x for url in urls for x in ("--url", url)]
    return world.run("crawl", "--scope", str(root), *flags, code=code)


@pytest.mark.parametrize(
    ("first", "reason"),
    [(403, "status=403"), (429, "status=429"), (CHALLENGE, "challenge=cloudflare")],
)
def test_crawl_url_asks_a_refusing_host_once(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: object, reason: str
) -> None:
    site = install(monkeypatch, {"https://ok.test/a": first})
    result = crawl_urls(
        world, pack(tmp_path), "https://ok.test/a", "https://www.ok.test/b", "https://ok.test/c",
        "https://other.test/",
    )  # fmt: skip
    assert site.asked == ["https://ok.test/a", "https://other.test/"]
    assert world.robots == ["https://ok.test/robots.txt", "https://other.test/robots.txt"]
    assert world.urls(SnapshotRow) == ["https://other.test/"]
    assert f"skipped https://ok.test/a {reason} refused" in result.stdout
    assert f"skipped https://www.ok.test/b not asked: {reason}" in result.stdout
    assert f"skipped https://ok.test/c not asked: {reason}" in result.stdout
    assert (
        f"sites left alone for the rest of this run: 1 ({reason} 1);"
        " 2 further address(es) not asked" in result.stderr
    )


@pytest.mark.parametrize("status", [404, 500, 503])
def test_other_errors_do_not_end_the_host(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    site = install(monkeypatch, {"https://ok.test/a": status})
    result = crawl_urls(world, pack(tmp_path), "https://ok.test/a", "https://ok.test/b")
    assert site.asked == ["https://ok.test/a", "https://ok.test/b"]
    assert "left alone" not in result.stderr


def test_robots_refusal_asks_no_page(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = install(monkeypatch, {})
    monkeypatch.setattr(cli, "get_robots", lambda url, **_: (403, b"", None))
    result = crawl_urls(world, pack(tmp_path), "https://ok.test/a", "https://ok.test/b")
    assert site.asked == []
    assert result.stdout.count("not asked: robots.txt status=403") == 2


def test_crawl_entity_ends_pages_and_documents(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    links = b'<a href="/one">1</a><a href="/two">2</a><a href="/x.pdf">x</a>'
    site = install(monkeypatch, {"https://ok.test/": links, "https://ok.test/one": 403})
    world.add(entity(1, "ok.test"), entity(2, "other.test"))
    root = pack(tmp_path, max_pages=5, discover_links=True, max_documents=2)
    result = world.run("crawl", "--scope", str(root))
    assert site.asked == ["https://ok.test/", "https://ok.test/one", "https://other.test/"]
    assert "skipped https://ok.test/two not asked: status=403" in result.stdout
    assert "skipped https://ok.test/x.pdf not asked: status=403" in result.stdout
    assert "2 further address(es) not asked" in result.stderr
    again = world.run("crawl", "--scope", str(root))  # the unit is done: not asked again
    assert "skipped 2" in again.stdout and len(site.asked) == 3


def test_a_refused_document_ends_the_host(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    links = b'<a href="/x.pdf">x</a><a href="/y.pdf">y</a>'
    site = install(monkeypatch, {"https://ok.test/": links, "https://ok.test/x.pdf": 429})
    world.add(entity(1, "ok.test"))
    result = world.run("crawl", "--scope", str(pack(tmp_path, max_pages=1, max_documents=2)))
    assert site.asked == ["https://ok.test/", "https://ok.test/x.pdf"]
    assert "skipped https://ok.test/y.pdf not asked: status=429" in result.stdout


def test_a_redirect_ends_the_host_that_answered(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    away = "https://away.test/"
    site = install(
        monkeypatch, {"https://ok.test/a": away, "https://ok.test/b": away, away: 403}
    )  # fmt: skip
    crawl_urls(world, pack(tmp_path), *(f"https://ok.test/{x}" for x in "abc"))
    assert site.asked == ["https://ok.test/a", away, "https://ok.test/b", "https://ok.test/c"]


# --- the page service -----------------------------------------------------------------------------


def service(answers: dict[str, object], asked: list[str]) -> FirecrawlFetcher:
    def transport(_url: str, body: bytes, _headers: object) -> tuple[int, bytes]:
        url = json.loads(body)["url"]
        asked.append(url)
        found = answers.get(url, (url, 200))
        if isinstance(found, int):
            return found, b""
        final, status = found  # type: ignore[misc]
        data = {"rawHtml": PAGE.decode(), "metadata": {"url": final, "statusCode": status}}
        return 200, json.dumps({"success": True, "data": data}).encode()

    return FirecrawlFetcher("http://service.invalid", transport)


@pytest.mark.parametrize(
    ("first", "code"),
    [
        (("https://ok.test/a", 403), 0),
        (("https://ok.test/a", 429), 0),
        (429, 1),  # the service's own answer: a failure, but not retried
        (("https://away.test/", 403), 0),  # it followed the redirect itself
        (("https://kept.test/", 200), 0),  # into a site that is not crawled again
    ],
)
def test_page_service_asks_a_refusing_host_once(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: object, code: int
) -> None:
    asked: list[str] = []
    fetcher = service({"https://ok.test/a": first}, asked)
    monkeypatch.setattr(cli, "_make_fetcher", lambda: fetcher)
    monkeypatch.setattr(cli, "probe_redirect", lambda url, **_: (200, None))
    root = pack(tmp_path, [{**ENTRY, "domain": "kept.test"}])
    result = world.run(
        "crawl", "--scope", str(root), "--page-service", "offline fake",
        "--url", "https://ok.test/a", "--url", "https://ok.test/b", code=code,
    )  # fmt: skip
    assert asked == ["https://ok.test/a"]
    assert world.urls(SnapshotRow) == []
    assert "retry" not in result.stdout and "https://ok.test/b not asked: " in result.stdout


def test_other_transient_errors_are_still_left_to_the_retry() -> None:
    class Inner:
        def __init__(self, message: str) -> None:
            self.message = message

        def fetch(self, url: str, *, render_js: bool = False) -> FetchResult:
            raise TransientFetchError(self.message)

    refused = RefusedHosts()
    with pytest.raises(TransientFetchError):
        RefusalFetcher(Inner("HTTP 503"), refused).fetch("https://ok.test/")
    assert refused.reasons() == {}
    with pytest.raises(FetchError) as caught:
        RefusalFetcher(Inner("HTTP 429"), refused).fetch("https://ok.test/")
    assert not isinstance(caught.value, TransientFetchError)
    with pytest.raises(SiteRefusedError):
        RefusalFetcher(Inner("never asked"), refused).fetch("https://ok.test/b")


@pytest.mark.parametrize("follows_redirects", [False, True])
def test_refusal_fetcher_records_site_refused_error_from_inner(follows_redirects: bool) -> None:
    class Inner:
        def fetch(self, url: str, *, render_js: bool = False) -> FetchResult:
            raise SiteRefusedError("challenge=cloudflare", final_url="https://away.test/doc.pdf")

    refused = RefusedHosts()
    client = RefusalFetcher(Inner(), refused, follows_redirects=follows_redirects)
    with pytest.raises(SiteRefusedError, match="^challenge=cloudflare$"):
        client.fetch("https://ok.test/doc.pdf")
    assert refused.reason("https://away.test/") == "challenge=cloudflare"
    if follows_redirects:
        assert refused.reason("https://ok.test/") == "challenge=cloudflare"
    else:
        assert refused.reason("https://ok.test/") is None


# --- dossier-sources ------------------------------------------------------------------------------

SITEMAP = b"<urlset>" + b"".join(
    b"<url><loc>https://ok.test/%s</loc></url>" % p for p in (b"a", b"b", b"c.pdf")
) + b"</urlset>"  # fmt: skip


def dossier(
    world: World, tmp_path: Path, root: Path, *, live: bool = True
) -> tuple[dict[str, object], list[str]]:
    out = tmp_path / "out"
    cli.run_dossier_sources(
        root, out, status="in_scope", page_cap=10, live=live,
        price=DossierPrice("m", 1, 1, "t"), input_cap=1000, output_tokens=1, prompt_overhead=1,
    )  # fmt: skip
    lines = (out / "1" / "pages.jsonl").read_text(encoding="utf-8").splitlines()
    return json.loads((out / "report.json").read_text()), [json.loads(x)["url"] for x in lines]


def stored(url: str, i: int = 1) -> tuple[SnapshotRow, ChunkRow]:
    return (
        SnapshotRow(
            id=i, entity_id=1, url=url, final_url=url, content_type="text/html",
            sha256="0" * 64, fetched_at=WHEN, source_kind="web",
        ),
        ChunkRow(
            snapshot_id=i, seq=0, text=f"Stored words number {i}.", heading_path=[],
            char_start=0, char_end=22,
        ),
    )  # fmt: skip


@pytest.mark.parametrize(
    ("sitemap", "page", "pages_asked", "sitemaps_asked", "not_asked"),
    [
        ((200, SITEMAP), 403, 1, 1, 2),
        ((200, SITEMAP), CHALLENGE, 1, 1, 2),
        ((429, b""), PAGE, 0, 1, 1),  # the second usual sitemap address is not tried
        ((200, CHALLENGE), PAGE, 0, 1, 1),
    ],
)
def test_dossier_sources_ends_the_host(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    sitemap: tuple[int, bytes], page: object, pages_asked: int, sitemaps_asked: int, not_asked: int,
) -> None:  # fmt: skip
    maps: list[str] = []

    def capped(url: str, **_: object) -> tuple[int, bytes]:
        maps.append(url)
        return sitemap

    monkeypatch.setattr(cli, "get_capped", capped)
    site = install(monkeypatch, dict.fromkeys(
        ("https://ok.test/a", "https://ok.test/b", "https://ok.test/c.pdf"), page
    ))  # fmt: skip
    world.add(entity(1, "ok.test"), *stored("https://ok.test/old"))
    report, urls = dossier(world, tmp_path, pack(tmp_path))
    assert (len(site.asked), len(maps)) == (pages_asked, sitemaps_asked)
    assert urls == ["https://ok.test/old"]
    assert report["refused_not_asked"] == not_asked
    assert sum(report["refused_hosts"].values()) == 1  # type: ignore[attr-defined]
    captured = capsys.readouterr()
    assert captured.out.count(" not asked: ") == not_asked
    assert f"{not_asked} further address(es) not asked" in captured.err


def test_sitemap_redirect_ends_the_host_that_answered(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    accepted: list[bool] = []

    def capped(url: str, *, accept_redirect, **_: object) -> tuple[int, bytes]:  # noqa: ANN001
        accepted.append(accept_redirect("https://maps.test/s.xml"))
        return (403, b"") if accepted[-1] else (301, b"")

    monkeypatch.setattr(cli, "get_capped", capped)
    web = cli._live_dossier_web(ExcludedDomains())
    assert web.get("https://ok.test/s.xml") is None and web.get("https://ok.test/t.xml") is None
    assert accepted == [True, False]
    assert web.refused.reason("https://maps.test/") == "status=403"
    assert web.refused.reason("https://ok.test/") is None


# --- no_crawl_domains -------------------------------------------------------------------------------

KEPT = {**ENTRY, "domain": "kept.test", "reason": "answered 403 to the named client"}


def test_pack_field_is_optional_and_has_the_same_shape(tmp_path: Path) -> None:
    (entry,) = load_scope_pack(pack(tmp_path, [KEPT])).scope.no_crawl_domains
    assert (entry.domain, entry.reason, entry.since.isoformat()) == (
        "kept.test", KEPT["reason"], "2026-01-31",
    )  # fmt: skip
    path = tmp_path / "pack" / "scope.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    del data["no_crawl_domains"]
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    assert load_scope_pack(tmp_path / "pack").scope.no_crawl_domains == []
    assert load_scope_pack(EXAMPLE).scope.no_crawl_domains


@pytest.mark.parametrize(
    "no_crawl",
    [
        [{**KEPT, "domain": "www.kept.test"}],
        [{**KEPT, "reason": " "}],
        [{"domain": "kept.test", "reason": "x"}],
        [KEPT, {**KEPT, "domain": "KEPT.test."}],
    ],
)
def test_pack_field_is_validated(tmp_path: Path, no_crawl: object) -> None:
    with pytest.raises(ScopePackError):
        load_scope_pack(pack(tmp_path, no_crawl))


def test_a_domain_may_be_in_both_lists(tmp_path: Path) -> None:
    """Both mean that no request goes there; the stored pages are used either way (SITE-721)."""
    shop = {**KEPT, "domain": "shop.kept.test"}
    for lists in (([KEPT], [KEPT]), ([shop], [KEPT])):
        assert load_scope_pack(pack(tmp_path, *lists)).scope.no_crawl_domains
    scope = load_scope_pack(pack(tmp_path, [KEPT], [shop])).scope
    barred = FetchBarred(
        ExcludedDomains(e.domain for e in scope.excluded_domains),
        [e.domain for e in scope.no_crawl_domains],
    )
    assert barred.why("https://shop.kept.test/") == "excluded"
    assert barred.why("https://www.kept.test/") == "not crawled again"


def test_crawl_sends_nothing_to_a_kept_site(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = install(monkeypatch, {"https://ok.test/r": "https://www.kept.test/r"})
    result = crawl_urls(
        world, pack(tmp_path, [KEPT]), "https://kept.test/", "https://a.kept.test/x",
        "https://ok.test/r", "https://ok.test/a",
    )  # fmt: skip
    assert site.asked == ["https://ok.test/r", "https://ok.test/a"]
    assert world.robots == ["https://ok.test/robots.txt"]
    assert "skipped https://kept.test/ not crawled again" in result.stdout
    assert "sites not crawled again: 3 address(es) not asked" in result.stderr
    assert "excluded domains" not in result.stderr
    world.add(entity(1, "kept.test"), entity(2, "ok.test"))
    world.run("crawl", "--scope", str(pack(tmp_path, [KEPT], max_pages=1)))
    assert not any("kept.test" in u for u in site.asked + world.robots)
    with world.engine.connect() as conn:  # no unit: taking the entry out crawls it
        keys = conn.execute(sa.text("SELECT unit_key FROM work_unit")).scalars().all()
    assert keys == ["2"]


@pytest.mark.parametrize("lists", [([KEPT], []), ([], [KEPT])], ids=["no_crawl", "excluded"])
def test_dossier_sources_uses_the_stored_pages_of_a_barred_site(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lists: tuple[object, object]
) -> None:
    asked: list[str] = []
    monkeypatch.setattr(cli, "get_capped", lambda url, **_: asked.append(url) or (200, SITEMAP))
    site = install(monkeypatch, {})
    world.add(entity(1, "kept.test"), *stored("https://kept.test/old"))
    _, urls = dossier(world, tmp_path, pack(tmp_path, *lists))
    assert urls == ["https://kept.test/old"]
    assert asked + site.asked + world.robots == []


# --- register readers -------------------------------------------------------------------------------


@pytest.mark.parametrize("reader", [ytj_api, scb_api, ch_api])
def test_register_readers_send_a_generic_name(reader: object) -> None:
    name = reader.USER_AGENT  # type: ignore[attr-defined]
    assert name == "register-reader/1.0 (automated)"


# --- pre-fetch redirect probe (CRAWL-742) ---------------------------------------------------------


class _RecordingFetcher:
    def __init__(self, final_url: str | None = None) -> None:
        self.asked: list[str] = []
        self._final_url = final_url

    def fetch(self, url: str, *, render_js: bool = False) -> FetchResult:
        self.asked.append(url)
        return answer(self._final_url or url, 200, PAGE)


@pytest.mark.parametrize("status", [301, 302])
def test_excluding_fetcher_probe_blocks_single_hop_redirect_to_barred(status: int) -> None:
    probed: list[str] = []

    def probe(url: str) -> tuple[int, str | None]:
        probed.append(url)
        return status, "https://barred.test/landing"

    inner = _RecordingFetcher()
    excluded = FetchBarred(ExcludedDomains(), ["barred.test"])
    fetcher = ExcludingFetcher(inner, excluded, probe_redirect=probe)
    with pytest.raises(SiteExcludedError, match="not crawled again"):
        fetcher.fetch("https://ok.test/go")
    assert inner.asked == []
    assert probed == ["https://ok.test/go"]


def test_excluding_fetcher_probe_blocks_multi_hop_redirect_without_probing_barred() -> None:
    probed: list[str] = []
    hops = {
        "https://a.test/start": (301, "https://b.test/mid"),
        "https://b.test/mid": (302, "https://barred.test/end"),
    }

    def probe(url: str) -> tuple[int, str | None]:
        probed.append(url)
        return hops[url]

    inner = _RecordingFetcher()
    excluded = ExcludedDomains(["barred.test"])
    fetcher = ExcludingFetcher(inner, excluded, probe_redirect=probe)
    with pytest.raises(SiteExcludedError, match="excluded"):
        fetcher.fetch("https://a.test/start")
    assert inner.asked == []
    assert probed == ["https://a.test/start", "https://b.test/mid"]


def test_excluding_fetcher_probe_resolves_relative_location() -> None:
    probed: list[str] = []
    hops = {
        "https://a.test/dir/start": (302, "/step"),
        "https://a.test/step": (307, "https://barred.test/final"),
    }

    def probe(url: str) -> tuple[int, str | None]:
        probed.append(url)
        return hops[url]

    inner = _RecordingFetcher()
    excluded = ExcludedDomains(["barred.test"])
    fetcher = ExcludingFetcher(inner, excluded, probe_redirect=probe)
    with pytest.raises(SiteExcludedError):
        fetcher.fetch("https://a.test/dir/start")
    assert inner.asked == []
    assert probed == ["https://a.test/dir/start", "https://a.test/step"]


def test_excluding_fetcher_probe_stops_on_redirect_loop_and_falls_through() -> None:
    probed: list[str] = []
    hops = {
        "https://a.test/1": (302, "https://b.test/2"),
        "https://b.test/2": (302, "https://a.test/1"),
    }

    def probe(url: str) -> tuple[int, str | None]:
        probed.append(url)
        return hops[url]

    inner = _RecordingFetcher()
    excluded = ExcludedDomains(["barred.test"])
    fetcher = ExcludingFetcher(inner, excluded, probe_redirect=probe)
    result = fetcher.fetch("https://a.test/1")
    assert result.status == 200
    assert probed == ["https://a.test/1", "https://b.test/2"]
    assert inner.asked == ["https://a.test/1"]


def test_excluding_fetcher_probe_exception_falls_through() -> None:
    def probe(url: str) -> tuple[int, str | None]:
        raise OSError("network timeout")

    inner = _RecordingFetcher()
    excluded = ExcludedDomains(["barred.test"])
    fetcher = ExcludingFetcher(inner, excluded, probe_redirect=probe)
    result = fetcher.fetch("https://ok.test/a")
    assert result.status == 200
    assert inner.asked == ["https://ok.test/a"]


@pytest.mark.parametrize("status", [200, 405, 403])
def test_excluding_fetcher_probe_non_3xx_falls_through(status: int) -> None:
    probed: list[str] = []

    def probe(url: str) -> tuple[int, str | None]:
        probed.append(url)
        return status, None

    inner = _RecordingFetcher()
    excluded = ExcludedDomains(["barred.test"])
    fetcher = ExcludingFetcher(inner, excluded, probe_redirect=probe)
    result = fetcher.fetch("https://ok.test/a")
    assert result.status == 200
    assert probed == ["https://ok.test/a"]
    assert inner.asked == ["https://ok.test/a"]


def test_excluding_fetcher_post_fetch_backstop_catches_js_redirect() -> None:
    inner = _RecordingFetcher(final_url="https://barred.test/js-target")
    excluded = ExcludedDomains(["barred.test"])
    fetcher = ExcludingFetcher(inner, excluded, probe_redirect=lambda url: (200, None))
    with pytest.raises(SiteExcludedError, match="excluded"):
        fetcher.fetch("https://ok.test/js")
    assert inner.asked == ["https://ok.test/js"]


def test_refusal_fetcher_with_probe_ends_redirecting_host_with_zero_inner_calls() -> None:
    inner = _RecordingFetcher()
    excluded = FetchBarred(ExcludedDomains(), ["barred.test"])
    refused = RefusedHosts()
    fetcher = RefusalFetcher(
        ExcludingFetcher(
            inner,
            excluded,
            probe_redirect=lambda url: (302, "https://barred.test/target"),
        ),
        refused,
        follows_redirects=True,
    )
    with pytest.raises(SiteExcludedError):
        fetcher.fetch("https://ok.test/a")
    assert inner.asked == []
    assert refused.reason("https://ok.test/b") == "redirect to a barred site"


def test_site_fetcher_wires_probe_redirect_only_for_firecrawl_with_exclusions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probed: list[str] = []

    def fake_probe(url: str, *, user_agent: str, timeout_s: float) -> tuple[int, str | None]:
        probed.append(url)
        assert user_agent == cli.USER_AGENT
        assert timeout_s == cli._HTTP_TIMEOUT_S
        return 302, "https://barred.test/x"

    monkeypatch.setattr(cli, "probe_redirect", fake_probe)

    asked: list[str] = []
    fc = service({}, asked)
    excluded = ExcludedDomains(["barred.test"])
    refused = RefusedHosts()
    wrapped = cli._site_fetcher(fc, excluded, refused)
    with pytest.raises(SiteExcludedError):
        wrapped.fetch("https://ok.test/a")
    assert probed == ["https://ok.test/a"]
    assert asked == []
    assert refused.reason("https://ok.test/b") == "redirect to a barred site"

    # Empty exclusions -> no probe wired
    probed.clear()
    wrapped_empty = cli._site_fetcher(fc, ExcludedDomains(), RefusedHosts())
    assert wrapped_empty.fetch("https://ok.test/a").status == 200
    assert probed == []
    assert asked == ["https://ok.test/a"]

    # Non-Firecrawl fetcher -> no probe wired
    probed.clear()
    plain = _RecordingFetcher()
    wrapped_plain = cli._site_fetcher(plain, excluded, RefusedHosts())
    assert wrapped_plain.fetch("https://ok.test/a").status == 200
    assert probed == []
    assert plain.asked == ["https://ok.test/a"]
