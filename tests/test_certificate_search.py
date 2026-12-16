"""CERT-715: certificate search adapter on invented answers; no network."""

from __future__ import annotations

import hashlib
import json
import time
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

import adapters.certificate_search as certificate_search_module
from adapters.certificate_search import (
    MIN_DELAY_S,
    USER_AGENT,
    CertificateSearch,
    CertificateSearchError,
    SearchSpec,
    _wildcard_bars,
    name_relation,
    query_text,
)
from adapters.crawl_policy import MAX_ROBOTS_BYTES
from adapters.fetcher import FetchError
from core.tender_match import LEGAL_FORMS, normalise_supplier

URL = "https://certs.example/api/search"
SEARCH = {
    "kind": "search",
    "url": URL,
    "query_field": "company",
    "body": {"page": 1},
    "items": "data.rows",
    "page_size": 3,
    "total": "data.total",
    "expect": {"ok": True},
    "fields": {"holder": "owner", "number": "no", "standard": "std", "valid_to": "until"},
}
LIST = {
    "kind": "list",
    "url": "https://list.example/all",
    "fields": {"holder": "org", "number": "reg"},
    "constants": {"standard": "Invented scheme"},
}


def row(owner: object, no: str = "1") -> dict[str, object]:
    return {"owner": owner, "no": no, "std": "ISO 0000", "until": "2030-01-01"}


def answer(*rows: dict[str, object], total: object = None) -> bytes:
    count = len(rows) if total is None else total
    return json.dumps({"ok": True, "data": {"rows": list(rows), "total": count}}).encode()


class Site:
    """Fake site: fixed robots.txt and answer, every request logged; time moves only by sleep."""

    def __init__(self, body: bytes = b"", status: int = 200, robots=(404, b"", None)) -> None:
        self.body, self.status, self.robots_answer = body, status, robots
        self.log: list[tuple[str, str, float]] = []
        self.sent: list[dict[str, object]] = []
        self.now = 100.0

    def post(self, url, body, headers):
        self.log.append(("POST", url, self.now))
        self.sent.append(json.loads(body))
        assert headers["User-Agent"] == USER_AGENT
        return self.status, self.body

    def get(self, url):
        self.log.append(("GET", url, self.now))
        return self.status, self.body

    def robots(self, url):
        self.log.append(("ROBOTS", url, self.now))
        if isinstance(self.robots_answer, Exception):
            raise self.robots_answer
        return self.robots_answer

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def source(self, params: dict[str, object] = SEARCH, **extra: object) -> CertificateSearch:
        return CertificateSearch(
            name="certs", spec=SearchSpec.model_validate({**params, **extra}), post=self.post,
            get=self.get, robots=self.robots, sleep=self.sleep, monotonic=lambda: self.now,
            clock=lambda: datetime(2030, 1, 1, tzinfo=UTC),
        )  # fmt: skip


def test_one_hit_is_mapped_with_receipt_data() -> None:
    body = answer(row("Alpha Testing Oy\nSmalltown", "A-1"))
    site = Site(body)
    got = site.source().lookup("Alpha Testing")
    assert [(c.holder, c.site, c.number, c.standard, c.valid_to) for c in got.certificates] == [
        ("Alpha Testing Oy", "Smalltown", "A-1", "ISO 0000", "2030-01-01")
    ]
    assert site.sent == [{"page": 1, "company": "Alpha Testing"}]
    assert (got.url, got.status, got.complete) == (URL, 200, True)
    assert got.stored == body and got.sha256 == hashlib.sha256(body).hexdigest()
    assert got.fetched_utc == datetime(2030, 1, 1, tzinfo=UTC)


def test_no_hit_is_a_complete_empty_answer() -> None:
    got = Site(answer()).source().lookup("Nobody")
    assert got.certificates == () and got.complete


@pytest.mark.parametrize(("rows", "total"), [(3, 3), (2, 9)])
def test_cut_answer_is_not_complete(rows: int, total: int) -> None:
    body = answer(*(row(f"Holder {i}") for i in range(rows)), total=total)
    assert not Site(body).source().lookup("Holder").complete


def test_more_flag_marks_the_answer_cut() -> None:
    body = json.dumps({"ok": True, "more": True, "data": {"rows": [row("A")], "total": 1}}).encode()
    assert not Site(body).source(more="more").lookup("Aaa").complete


@pytest.mark.parametrize(
    "robots",
    [
        (200, b"User-agent: *\nDisallow: /api/", None),
        (200, b"User-agent: *\nDisallow: /*/search", None),  # wildcard, unknown to the stdlib
        (403, b"", None),
        (401, b"", None),
        (500, b"", None),
        (302, b"", None),
        OSError("down"),
    ],
)
def test_robots_that_bars_or_cannot_be_read_stops_before_any_search(robots: object) -> None:
    site = Site(answer(), robots=robots)
    source = site.source()
    for _ in range(2):
        with pytest.raises(CertificateSearchError, match="robots"):
            source.lookup("Alpha")
    assert [kind for kind, _, _ in site.log] == ["ROBOTS"]


def test_robots_404_or_open_file_allows() -> None:
    for robots in ((404, b"", None), (200, b"User-agent: *\nDisallow: /private/", None)):
        assert Site(answer(), robots=robots).source().lookup("Alpha").complete


@pytest.mark.parametrize("status", [401, 403, 429, 503, 302])
def test_refusal_stops_the_source_for_the_run(status: int) -> None:
    site = Site(b"", status=status)
    source = site.source()
    with pytest.raises(CertificateSearchError, match=str(status)):
        source.lookup("Alpha")
    with pytest.raises(CertificateSearchError):
        source.lookup("Beta")
    assert [kind for kind, _, _ in site.log] == ["ROBOTS", "POST"]


@pytest.mark.parametrize(
    "body",
    [
        b"<html>Are you human?</html>",  # refusal page with status 200
        b"[]",
        json.dumps({"ok": True, "data": {"results": [], "total": 0}}).encode(),  # list renamed
        json.dumps({"ok": True, "data": {"rows": []}}).encode(),  # total gone
        json.dumps({"ok": False, "data": {"rows": [], "total": 0}}).encode(),  # site says failed
        answer(total=4),  # says hits, shows none
        answer({"name": "Alpha", "no": "1", "std": "x", "until": "y"}),  # holder renamed
        answer({"owner": "Alpha", "no": "1", "std": "x"}),  # one mapped field gone
        answer(row(None)),  # no holder at all
    ],
)
def test_changed_layout_fails_loudly(body: bytes) -> None:
    with pytest.raises(CertificateSearchError):
        Site(body).source().lookup("Alpha")


def test_requests_are_spaced_cached_and_bounded() -> None:
    site = Site(answer())
    source = site.source(max_requests=3)
    for query in ("Alpha", "Alpha", "Beta"):
        source.lookup(query)
    times = [t for _, _, t in site.log]
    assert len(times) == 3 == source.requests
    assert all(b - a >= MIN_DELAY_S for a, b in zip(times, times[1:], strict=False))
    with pytest.raises(CertificateSearchError, match="budget"):
        source.lookup("Gamma")
    assert len(site.log) == 3


def test_longer_crawl_delay_is_kept() -> None:
    site = Site(answer(), robots=(200, b"User-agent: *\nCrawl-delay: 7\n", None))
    source = site.source()
    source.lookup("Alpha")
    source.lookup("Beta")
    assert site.log[2][2] - site.log[1][2] >= 7


def test_oversized_answer_is_refused() -> None:
    body = json.dumps([{"org": "x" * 50, "reg": "1"}]).encode()
    with pytest.raises(CertificateSearchError, match="bytes"):
        Site(body).source(LIST, max_bytes=20).lookup("Alpha")

    def post(*_: object) -> tuple[int, bytes]:
        raise FetchError("response exceeds 20 bytes")

    site = Site()
    site.post = post  # type: ignore[method-assign]
    with pytest.raises(CertificateSearchError, match="FetchError"):
        site.source().lookup("Alpha")


def test_short_query_is_refused_without_a_request() -> None:
    site = Site(answer())
    with pytest.raises(ValueError, match="3 characters"):
        site.source().lookup("ab")
    assert site.log == []


def test_list_is_read_once_and_stored_without_unmapped_fields() -> None:
    rows = [{"org": "Alpha Oy", "reg": "R1", "contactPerson": "Invented Person"}]
    raw = json.dumps(rows).encode()
    site = Site(raw)
    source = site.source(LIST)
    first, second = source.lookup("Alpha"), source.lookup("Beta")
    assert [kind for kind, _, _ in site.log] == ["ROBOTS", "GET"]
    assert first.certificates == second.certificates and first.complete
    assert first.certificates[0].standard == "Invented scheme"
    assert b"Invented Person" not in first.stored
    assert json.loads(first.stored) == [{"org": "Alpha Oy", "reg": "R1"}]
    assert first.sha256 == hashlib.sha256(first.stored).hexdigest()
    assert first.raw_sha256 == hashlib.sha256(raw).hexdigest()


def test_empty_list_is_a_changed_layout() -> None:
    with pytest.raises(CertificateSearchError):
        Site(b"[]").source(LIST).lookup("Alpha")


@pytest.mark.parametrize(
    "change",
    [
        {"url": "http://certs.example/api"},
        {"max_requests": 81},
        {"query_field": None},
        {"page_size": None},
        {"fields": {"number": "no"}},
        {"fields": {"holder": "owner", "colour": "c"}},
        {"unknown": 1},
    ],
)
def test_bad_declaration_is_refused(change: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SearchSpec.model_validate({**SEARCH, **change})


@pytest.mark.parametrize(
    ("holder", "name", "relation"),
    [
        ("ALPHA Testing Oy", "Alpha Testing", "match"),
        ("Alpha Testing Sweden AB", "Alpha Testing Oy", "near"),
        ("Alpha", "Alpha Testing Oy", "near"),
        ("Alpha Testing Ltd", "Alpha Testing Oy", "near"),  # another legal form: another company
        ("Alpha Testing Limited", "Alpha Testing Ltd.", "match"),
        ("Alphabet Testing Oy", "Alpha Testing Oy", "other"),
        ("Testing Works Oy", "Alpha Testing Oy", "other"),
        ("", "Alpha Testing Oy", "other"),
    ],
)
def test_name_relation(holder: str, name: str, relation: str) -> None:
    assert name_relation(holder, name, normalise_supplier, LEGAL_FORMS) == relation


def test_query_text_drops_the_legal_form_and_brackets_only() -> None:
    assert query_text("Älpha-Testing Oy (alpha.example)", LEGAL_FORMS) == "Älpha-Testing"
    assert query_text("Alpha Group, LLC", LEGAL_FORMS) == "Alpha Group"
    assert query_text("Oy", LEGAL_FORMS) == "Oy"


def test_deeply_nested_json_stops_source_with_certificate_search_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_loads = json.loads

    def _boom(raw: object) -> object:
        if raw == b"nested":
            raise RecursionError("maximum recursion depth exceeded")
        return real_loads(raw)  # type: ignore[arg-type]

    monkeypatch.setattr(certificate_search_module.json, "loads", _boom)
    site = Site(b"nested")
    source = site.source()
    with pytest.raises(CertificateSearchError, match="nested too deeply"):
        source.lookup("Alpha")
    with pytest.raises(CertificateSearchError, match="stopped"):
        source.lookup("Beta")
    assert [kind for kind, _, _ in site.log] == ["ROBOTS", "POST"]


@pytest.mark.parametrize(
    "change",
    [
        {"page_size": True},
        {"page_size": False},
        {"max_bytes": True},
        {"max_bytes": False},
        {"max_requests": True},
        {"max_requests": False},
    ],
)
def test_search_spec_rejects_bool_for_int_fields(change: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SearchSpec.model_validate({**SEARCH, **change})


@pytest.mark.parametrize("bad_name", ["", "   ", "\t\n", None, 123])
def test_certificate_search_rejects_blank_or_non_str_name(bad_name: object) -> None:
    site = Site(answer())
    with pytest.raises(ValueError, match="name"):
        CertificateSearch(
            name=bad_name,  # type: ignore[arg-type]
            spec=SearchSpec.model_validate(SEARCH),
            post=site.post,
            get=site.get,
            robots=site.robots,
            sleep=site.sleep,
            monotonic=lambda: site.now,
        )


def test_fetch_robots_caps_body_to_max_robots_bytes() -> None:
    prefix = b"User-agent: *\n"
    padding = b"#" * (MAX_ROBOTS_BYTES - len(prefix) + 64)
    tail = b"\nDisallow: /*/search\n"
    site = Site(answer(), robots=(200, prefix + padding + tail, None))
    source = site.source()
    got = source.lookup("Alpha")
    assert got.complete
    assert len(source._robots_body) == MAX_ROBOTS_BYTES


def test_wildcard_bars_collapses_consecutive_wildcards() -> None:
    assert _wildcard_bars("User-agent: *\nDisallow: /***/search$\n", URL)
    assert not _wildcard_bars("User-agent: *\nDisallow: /***/search$\n", f"{URL}/extra")
    # Collapsing consecutive '*' avoids exponential backtracking on repeated wildcards.
    pathological = "User-agent: *\nDisallow: /" + "*" * 40 + "nomatch\n"
    target = "https://certs.example/" + "a" * 30
    started = time.monotonic()
    assert not _wildcard_bars(pathological, target)
    assert time.monotonic() - started < 0.5
