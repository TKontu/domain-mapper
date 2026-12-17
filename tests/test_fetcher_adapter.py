"""Tests for the Fetcher adapter protocol and in-memory fake (AD-06)."""

from __future__ import annotations

import dataclasses
import hashlib
from datetime import UTC, datetime, timedelta, timezone

import pytest

from adapters.fetcher import Fetcher, FetchError, FetchResult, InMemoryFetcher

WHEN = datetime(2026, 1, 1, tzinfo=UTC)


def page(url: str, body: bytes = b"<html>hi</html>", status: int = 200) -> FetchResult:
    return FetchResult(
        final_url=url,
        status=status,
        content_type="text/html",
        body_bytes=body,
        headers={"Content-Type": "text/html"},
        fetched_at=WHEN,
    )


def test_fake_satisfies_protocol() -> None:
    assert isinstance(InMemoryFetcher({}), Fetcher)

    class NoFetch:
        pass

    assert not isinstance(NoFetch(), Fetcher)


def test_fields_are_exactly_contract() -> None:
    names = [f.name for f in dataclasses.fields(FetchResult)]
    assert names == ["final_url", "status", "content_type", "body_bytes", "headers", "fetched_at"]


def test_fetch_returns_canned_result() -> None:
    r = page("https://a.example/")
    f = InMemoryFetcher({"https://a.example/": r})
    assert f.fetch("https://a.example/") == r
    assert f.calls == [("https://a.example/", False)]


def test_render_js_accepted_and_recorded() -> None:
    f = InMemoryFetcher({"https://a.example/": page("https://a.example/")})
    f.fetch("https://a.example/", render_js=True)
    assert f.calls == [("https://a.example/", True)]


def test_unknown_url_raises() -> None:
    with pytest.raises(FetchError):
        InMemoryFetcher({}).fetch("https://missing.example/")


@pytest.mark.parametrize("url", ["ftp://a.example/", "file:///etc/passwd", "a.example", ""])
def test_non_http_url_rejected(url: str) -> None:
    f = InMemoryFetcher({url: page("https://a.example/")})
    with pytest.raises(FetchError):
        f.fetch(url)


def test_redirect_hop_changes_final_url() -> None:
    f = InMemoryFetcher(
        {"https://b.example/new": page("https://b.example/new")},
        redirects={"http://a.example/old": "https://b.example/new"},
    )
    r = f.fetch("http://a.example/old")
    assert r.final_url == "https://b.example/new"


def test_redirect_to_unknown_raises() -> None:
    f = InMemoryFetcher({}, redirects={"https://a.example/": "https://b.example/"})
    with pytest.raises(FetchError):
        f.fetch("https://a.example/")


def test_max_body_bound() -> None:
    f = InMemoryFetcher({"https://a.example/": page("https://a.example/", b"x" * 11)}, max_bytes=10)
    with pytest.raises(FetchError):
        f.fetch("https://a.example/")
    ok = InMemoryFetcher(
        {"https://a.example/": page("https://a.example/", b"x" * 10)}, max_bytes=10
    )
    assert len(ok.fetch("https://a.example/").body_bytes) == 10


def test_invalid_max_bytes() -> None:
    with pytest.raises(FetchError):
        InMemoryFetcher({}, max_bytes=0)


def test_fetched_at_defaults_to_aware_utc() -> None:
    r = FetchResult("https://a.example/", 200, "text/html", b"")
    assert r.fetched_at.tzinfo is not None
    assert r.fetched_at.utcoffset() == timedelta(0)


def test_naive_fetched_at_raises() -> None:
    with pytest.raises(FetchError):
        FetchResult("https://a.example/", 200, "text/html", b"", fetched_at=datetime(2026, 1, 1))


def test_aware_non_utc_fetched_at_kept_as_given() -> None:
    tz = timezone(timedelta(hours=2))
    when = datetime(2026, 1, 1, 12, tzinfo=tz)
    r = FetchResult("https://a.example/", 200, "text/html", b"", fetched_at=when)
    assert r.fetched_at is when
    assert r.fetched_at.utcoffset() == timedelta(hours=2)


def test_result_frozen_and_headers_immutable() -> None:
    src = {"X-A": "1"}
    r = FetchResult("https://a.example/", 200, "text/html", b"", src, WHEN)
    src["X-A"] = "2"
    assert r.headers["X-A"] == "1"
    with pytest.raises(TypeError):
        r.headers["X-A"] = "3"  # type: ignore[index]
    with pytest.raises(dataclasses.FrozenInstanceError):
        r.status = 404  # type: ignore[misc]


def test_sha256_stable() -> None:
    body = b"hello"
    a = page("https://a.example/", body)
    b = page("https://a.example/", body)
    assert a.sha256 == b.sha256 == hashlib.sha256(body).hexdigest()


@pytest.mark.parametrize(
    "bad_url",
    [
        123,
        None,
        "https://a.example/\r\nX-Injected: 1",
        "https://a.example/\nfoo",
        "https://a.example:99999/",
        "https://a.example:notaport/",
        "https://[::1/",
    ],
)
def test_check_url_rejects_malformed_and_non_str(bad_url: object) -> None:
    f = InMemoryFetcher({})
    with pytest.raises(FetchError):
        f.fetch(bad_url)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "cred_url",
    [
        "https://alice:s3cr3t@a.example/path",
        "http://bob@a.example/",
        "ftp://carol:pw123@a.example/",
    ],
)
def test_check_url_rejects_credentials_without_echo(cred_url: str) -> None:
    f = InMemoryFetcher({})
    with pytest.raises(FetchError) as exc_info:
        f.fetch(cred_url)
    msg = str(exc_info.value)
    assert "s3cr3t" not in msg
    assert "pw123" not in msg
    assert "alice" not in msg
    assert "bob" not in msg
    assert "carol" not in msg


def test_redirect_to_credential_url_rejected_without_echo() -> None:
    secret_target = "https://alice:topsecret@b.example/"
    f = InMemoryFetcher({}, redirects={"https://a.example/": secret_target})
    with pytest.raises(FetchError) as exc_info:
        f.fetch("https://a.example/")
    assert "topsecret" not in str(exc_info.value)
    assert "alice" not in str(exc_info.value)


@pytest.mark.parametrize(
    "kwargs",
    [
        pytest.param({"final_url": ""}, id="empty-final-url"),
        pytest.param({"final_url": "   "}, id="blank-final-url"),
        pytest.param({"final_url": 123}, id="non-str-final-url"),
        pytest.param({"final_url": "https://a.example/\r\n"}, id="crlf-final-url"),
        pytest.param({"status": True}, id="bool-status"),
        pytest.param({"status": "200"}, id="str-status"),
        pytest.param({"content_type": 42}, id="non-str-content-type"),
        pytest.param({"body_bytes": "not-bytes"}, id="non-bytes-body"),
        pytest.param({"headers": [("X-A", "1")]}, id="non-mapping-headers"),
        pytest.param({"headers": {1: "1"}}, id="non-str-header-key"),
        pytest.param({"headers": {"X-A": 1}}, id="non-str-header-value"),
        pytest.param({"fetched_at": "2026-01-01T00:00:00Z"}, id="non-datetime-fetched-at"),
    ],
)
def test_fetch_result_validation(kwargs: dict[str, object]) -> None:
    base: dict[str, object] = {
        "final_url": "https://a.example/",
        "status": 200,
        "content_type": "text/html",
        "body_bytes": b"ok",
        "headers": {"Content-Type": "text/html"},
        "fetched_at": WHEN,
    }
    base.update(kwargs)
    with pytest.raises(FetchError):
        FetchResult(**base)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "results,redirects",
    [
        pytest.param(
            [("https://a.example/", page("https://a.example/"))], None, id="non-mapping-results"
        ),
        pytest.param({123: page("https://a.example/")}, None, id="non-str-result-key"),
        pytest.param({"https://a.example/": "not-a-result"}, None, id="non-result-value"),
        pytest.param(
            {}, [("https://a.example/", "https://b.example/")], id="non-mapping-redirects"
        ),
        pytest.param({}, {1: "https://b.example/"}, id="non-str-redirect-key"),
        pytest.param({}, {"https://a.example/": 2}, id="non-str-redirect-value"),
    ],
)
def test_in_memory_fetcher_init_validation(results: object, redirects: object) -> None:
    with pytest.raises(FetchError):
        InMemoryFetcher(results, redirects=redirects)  # type: ignore[arg-type]


def test_in_memory_fetcher_rejects_bool_max_bytes_and_non_bool_render_js() -> None:
    with pytest.raises(FetchError):
        InMemoryFetcher({}, max_bytes=True)
    f = InMemoryFetcher({"https://a.example/": page("https://a.example/")})
    with pytest.raises(FetchError):
        f.fetch("https://a.example/", render_js=1)  # type: ignore[arg-type]
    assert f.calls == []
