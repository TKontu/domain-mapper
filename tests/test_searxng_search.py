"""Tests for the SearXNG implementation of the Search protocol (AD-12). No network."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from adapters.search import Search, SearchError, SearchQuery, SearchResult
from adapters.searxng import (
    DEFAULT_RETRY_DELAY_SECONDS,
    TRANSIENT_STATUSES,
    HttpResponse,
    SearxngSearch,
    urllib_get_transport,
)

BASE = "http://search.invalid"


class FakeTransport:
    def __init__(self, response: HttpResponse | Exception) -> None:
        self.response = response
        self.calls: list[tuple[str, dict[str, str], float]] = []

    def __call__(self, url: str, *, headers: Mapping[str, str], timeout: float) -> HttpResponse:
        self.calls.append((url, dict(headers), timeout))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def ok(payload: Any) -> HttpResponse:
    return HttpResponse(status=200, body=json.dumps(payload).encode())


def hits(n: int) -> dict[str, Any]:
    return {
        "results": [
            {"url": f"https://h{i}.example/p", "title": f"T{i}", "content": f"S{i}"}
            for i in range(1, n + 1)
        ]
    }


def run(
    query: SearchQuery, response: HttpResponse | Exception
) -> tuple[list[SearchResult], FakeTransport]:
    t = FakeTransport(response)
    return SearxngSearch(BASE, transport=t, sleep=lambda _: None).search(query), t


def params(t: FakeTransport) -> tuple[str, dict[str, list[str]]]:
    assert len(t.calls) == 1
    parts = urlsplit(t.calls[0][0])
    return f"{parts.scheme}://{parts.netloc}{parts.path}", parse_qs(parts.query)


def test_satisfies_protocol() -> None:
    assert isinstance(SearxngSearch(BASE, transport=FakeTransport(ok(hits(0)))), Search)


def test_query_string_basic() -> None:
    _, t = run(SearchQuery("a b&c"), ok(hits(0)))
    path, q = params(t)
    assert path == BASE + "/search"
    assert q == {"q": ["a b&c"], "format": ["json"], "pageno": ["1"]}
    assert "a+b%26c" in t.calls[0][0] or "a%20b%26c" in t.calls[0][0]


def test_trailing_slash_base() -> None:
    t = FakeTransport(ok(hits(0)))
    SearxngSearch(BASE + "/", transport=t).search(SearchQuery("x"))
    assert params(t)[0] == BASE + "/search"


def test_language_and_site() -> None:
    _, t = run(SearchQuery("widgets", language="fi", site="a.example"), ok(hits(0)))
    q = params(t)[1]
    assert q["q"] == ["widgets site:a.example"]
    assert q["language"] == ["fi"]


def test_country_folded_into_language_locale() -> None:
    _, t = run(SearchQuery("w", language="fi", country="fi"), ok(hits(0)))
    assert params(t)[1]["language"] == ["fi-FI"]


def test_country_without_language_not_sent() -> None:
    out, t = run(SearchQuery("w", country="fi"), ok(hits(2)))
    q = params(t)[1]
    assert "language" not in q and "country" not in q
    assert all(r.country is None for r in out)


def test_mapping_and_ranks() -> None:
    out, _ = run(SearchQuery("w", language="en"), ok(hits(3)))
    assert out == [
        SearchResult(
            query="w",
            url=f"https://h{i}.example/p",
            title=f"T{i}",
            snippet=f"S{i}",
            rank=i,
            backend="searxng",
            language="en",
            country=None,
        )
        for i in (1, 2, 3)
    ]


def test_missing_title_content_default_empty() -> None:
    out, _ = run(SearchQuery("w"), ok({"results": [{"url": "http://x.example/"}]}))
    assert (out[0].title, out[0].snippet) == ("", "")


def test_null_title_content_default_empty() -> None:
    out, _ = run(
        SearchQuery("w"),
        ok({"results": [{"url": "http://x.example/", "title": None, "content": None}]}),
    )
    assert (out[0].title, out[0].snippet) == ("", "")


def test_limit_truncation() -> None:
    out, _ = run(SearchQuery("w", limit=2), ok(hits(5)))
    assert [r.rank for r in out] == [1, 2]


def test_bad_entry_beyond_limit_ignored() -> None:
    payload = hits(1)
    payload["results"].append({"url": 5})
    out, _ = run(SearchQuery("w", limit=1), ok(payload))
    assert len(out) == 1


@pytest.mark.parametrize("status", [301, 404, 500])
def test_non_2xx(status: int) -> None:
    with pytest.raises(SearchError, match=str(status)):
        run(SearchQuery("w"), HttpResponse(status=status, body=b'{"results": []}'))


@pytest.mark.parametrize(
    "body",
    [b"not json", b"[1]", b"{}", b'{"results": {}}', b'{"results": null}'],
)
def test_bad_body(body: bytes) -> None:
    with pytest.raises(SearchError):
        run(SearchQuery("w"), HttpResponse(status=200, body=body))


@pytest.mark.parametrize(
    "entry",
    [
        "str",
        {},
        {"url": 3},
        {"url": "ftp://x.example/"},
        {"url": "javascript:alert(1)"},
        {"url": "http://"},
        {"url": "http://x.example/", "title": 1},
        {"url": "http://x.example/", "content": []},
    ],
)
def test_bad_entry_raises(entry: Any) -> None:
    with pytest.raises(SearchError):
        run(SearchQuery("w"), ok({"results": [entry]}))


def test_transport_exception_wrapped() -> None:
    with pytest.raises(SearchError, match="OSError"):
        run(SearchQuery("w"), OSError("secret http://search.invalid detail"))


def test_error_message_does_not_leak_base_url() -> None:
    with pytest.raises(SearchError) as info:
        run(SearchQuery("w"), HttpResponse(status=500))
    assert "search.invalid" not in str(info.value)


def test_timeout_passed() -> None:
    t = FakeTransport(ok(hits(0)))
    SearxngSearch(BASE, transport=t, timeout=3).search(SearchQuery("w"))
    assert t.calls[0][2] == 3.0


@pytest.mark.parametrize("timeout", [0, -1, math.inf, math.nan, True, "5"])
def test_timeout_validation(timeout: Any) -> None:
    with pytest.raises(ValueError):
        SearxngSearch(BASE, transport=FakeTransport(ok(hits(0))), timeout=timeout)


@pytest.mark.parametrize("base", ["", "search.invalid", "ftp://search.invalid", 5])
def test_base_url_validation(base: Any) -> None:
    with pytest.raises(ValueError):
        SearxngSearch(base, transport=FakeTransport(ok(hits(0))))


def test_no_network_default_transport_not_called(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.request

    def boom(*a: object, **k: object) -> None:
        raise AssertionError("network used")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    run(SearchQuery("w"), ok(hits(1)))


def test_max_response_bytes_accepts_exact_cap() -> None:
    body = b'{"results": []}'
    out = SearxngSearch(
        BASE,
        transport=FakeTransport(HttpResponse(status=200, body=body)),
        max_response_bytes=len(body),
    ).search(SearchQuery("w"))
    assert out == []


def test_max_response_bytes_rejects_cap_plus_one() -> None:
    body = b'{"results": [], "pad": "secret_body_token"}'
    cap = len(body) - 1
    with pytest.raises(SearchError, match=f"response exceeds {cap} bytes") as info:
        SearxngSearch(
            BASE,
            transport=FakeTransport(HttpResponse(status=200, body=body)),
            max_response_bytes=cap,
        ).search(SearchQuery("w"))
    msg = str(info.value)
    assert "search.invalid" not in msg
    assert "secret_body_token" not in msg


@pytest.mark.parametrize("bad", [0, -1, True, 1.5])
def test_max_response_bytes_validation(bad: Any) -> None:
    with pytest.raises(ValueError):
        SearxngSearch(BASE, transport=FakeTransport(ok(hits(0))), max_response_bytes=bad)


@pytest.mark.parametrize("bad", [0, -1, True, 1.5])
def test_from_env_max_response_bytes_validation(monkeypatch: pytest.MonkeyPatch, bad: Any) -> None:
    monkeypatch.setenv("SEARXNG_URL", BASE)
    with pytest.raises(ValueError):
        SearxngSearch.from_env(transport=FakeTransport(ok(hits(0))), max_response_bytes=bad)


def test_from_env_forwards_max_response_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEARXNG_URL", BASE)
    body = b'{"results": []}'
    cap = len(body) - 1
    with pytest.raises(SearchError, match=f"response exceeds {cap} bytes"):
        SearxngSearch.from_env(
            transport=FakeTransport(HttpResponse(status=200, body=body)),
            max_response_bytes=cap,
        ).search(SearchQuery("w"))


class _FakeUrlopenResponse:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self._body = body
        self.status = status
        self.read_args: list[int | None] = []

    def read(self, n: int | None = None) -> bytes:
        self.read_args.append(n)
        return self._body if n is None else self._body[:n]

    def __enter__(self) -> _FakeUrlopenResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def test_urllib_get_transport_caps_read_and_raises_on_oversize(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import urllib.request

    fake = _FakeUrlopenResponse(b"x" * 100 + b"secret_body")
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout: fake)

    with pytest.raises(SearchError, match="response exceeds 16 bytes") as info:
        urllib_get_transport(
            "http://secret.invalid/search",
            headers={"Accept": "application/json"},
            timeout=5.0,
            max_bytes=16,
        )
    assert fake.read_args == [17]
    msg = str(info.value)
    assert "secret.invalid" not in msg
    assert "secret_body" not in msg


def test_urllib_get_transport_accepts_exact_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.request

    fake = _FakeUrlopenResponse(b"a" * 16)
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout: fake)

    resp = urllib_get_transport(
        "http://search.invalid/search",
        headers={"Accept": "application/json"},
        timeout=5.0,
        max_bytes=16,
    )
    assert fake.read_args == [17]
    assert resp == HttpResponse(status=200, body=b"a" * 16)


@pytest.mark.parametrize("bad", [0, -1, True, 1.5])
def test_urllib_get_transport_invalid_max_bytes(monkeypatch: pytest.MonkeyPatch, bad: Any) -> None:
    import urllib.request

    def boom(*a: object, **k: object) -> None:
        raise AssertionError("network used")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(ValueError):
        urllib_get_transport(
            "http://search.invalid/search",
            headers={},
            timeout=5.0,
            max_bytes=bad,
        )


def test_urllib_get_transport_closes_http_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.error
    import urllib.request
    from email.message import Message

    closed = False

    class _TrackingHTTPError(urllib.error.HTTPError):
        def close(self) -> None:
            nonlocal closed
            closed = True
            super().close()

    def raise_http_error(req: object, timeout: float) -> None:
        raise _TrackingHTTPError(
            "http://search.invalid/search", 503, "Service Unavailable", Message(), None
        )

    monkeypatch.setattr(urllib.request, "urlopen", raise_http_error)

    resp = urllib_get_transport("http://search.invalid/search", headers={}, timeout=5.0)
    assert resp == HttpResponse(status=503, body=b"")
    assert closed is True


def test_default_transport_passes_max_response_bytes_and_no_double_wrap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import urllib.request

    fake = _FakeUrlopenResponse(b"{" + b" " * 40 + b"}")
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout: fake)

    with pytest.raises(SearchError, match="response exceeds 16 bytes") as info:
        SearxngSearch(BASE, max_response_bytes=16).search(SearchQuery("w"))
    assert fake.read_args == [17]
    assert "transport failed" not in str(info.value)


@pytest.mark.parametrize(
    "body",
    [
        b"[" * 100_000 + b"]" * 100_000,
        b'{"a":' * 100_000 + b"1" + b"}" * 100_000,
    ],
)
def test_deeply_nested_json_raises_search_error(body: bytes) -> None:
    with pytest.raises(SearchError, match="response body is not valid JSON"):
        run(SearchQuery("w"), HttpResponse(status=200, body=body))


class SequenceTransport:
    def __init__(self, responses: list[HttpResponse | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, dict[str, str], float]] = []

    def __call__(self, url: str, *, headers: Mapping[str, str], timeout: float) -> HttpResponse:
        self.calls.append((url, dict(headers), timeout))
        if not self._responses:
            raise AssertionError("transport called more times than expected")
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def test_transient_constants() -> None:
    assert TRANSIENT_STATUSES == frozenset({408, 429, 500, 502, 503, 504})
    assert DEFAULT_RETRY_DELAY_SECONDS == 1.0


@pytest.mark.parametrize("status", sorted({408, 429, 500, 502, 503, 504}))
def test_transient_status_retries_once_and_succeeds(status: int) -> None:
    t = SequenceTransport([HttpResponse(status=status), ok(hits(2))])
    sleeps: list[float] = []
    out = SearxngSearch(
        BASE,
        transport=t,
        retry_delay=0.25,
        sleep=sleeps.append,
    ).search(SearchQuery("widgets"))
    assert len(out) == 2
    assert len(t.calls) == 2
    assert t.calls[0][0] == t.calls[1][0]
    assert sleeps == [0.25]


def test_two_consecutive_transient_statuses_fail_without_third_attempt() -> None:
    t = SequenceTransport(
        [
            HttpResponse(status=503),
            HttpResponse(status=502),
            ok(hits(1)),
        ]
    )
    sleeps: list[float] = []
    with pytest.raises(SearchError, match="HTTP 502") as info:
        SearxngSearch(
            BASE,
            transport=t,
            retry_delay=0.5,
            sleep=sleeps.append,
        ).search(SearchQuery("secret_query"))
    assert len(t.calls) == 2
    assert sleeps == [0.5]
    msg = str(info.value)
    assert "search.invalid" not in msg
    assert "secret_query" not in msg


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_non_transient_4xx_does_not_retry(status: int) -> None:
    t = SequenceTransport([HttpResponse(status=status)])
    sleeps: list[float] = []
    with pytest.raises(SearchError, match=f"HTTP {status}"):
        SearxngSearch(
            BASE,
            transport=t,
            retry_delay=0.5,
            sleep=sleeps.append,
        ).search(SearchQuery("w"))
    assert len(t.calls) == 1
    assert sleeps == []


def test_transport_exception_does_not_retry() -> None:
    t = SequenceTransport([OSError("boom http://search.invalid")])
    sleeps: list[float] = []
    with pytest.raises(SearchError, match="OSError") as info:
        SearxngSearch(
            BASE,
            transport=t,
            retry_delay=0.5,
            sleep=sleeps.append,
        ).search(SearchQuery("w"))
    assert len(t.calls) == 1
    assert sleeps == []
    assert "search.invalid" not in str(info.value)


def test_retry_transport_exception_after_transient_status() -> None:
    t = SequenceTransport(
        [
            HttpResponse(status=503),
            TimeoutError("timed out at http://search.invalid/search?q=secret_query"),
        ]
    )
    sleeps: list[float] = []
    with pytest.raises(SearchError, match="TimeoutError") as info:
        SearxngSearch(
            BASE,
            transport=t,
            retry_delay=0.5,
            sleep=sleeps.append,
        ).search(SearchQuery("secret_query"))
    assert len(t.calls) == 2
    assert sleeps == [0.5]
    msg = str(info.value)
    assert "search.invalid" not in msg
    assert "secret_query" not in msg


def test_oversized_and_json_errors_do_not_retry() -> None:
    sleeps: list[float] = []
    t_over = SequenceTransport([SearchError("response exceeds 16 bytes")])
    with pytest.raises(SearchError, match="response exceeds 16 bytes"):
        SearxngSearch(BASE, transport=t_over, sleep=sleeps.append).search(SearchQuery("w"))
    assert len(t_over.calls) == 1
    assert sleeps == []

    t_json = SequenceTransport([HttpResponse(status=200, body=b"not json")])
    with pytest.raises(SearchError, match="not valid JSON"):
        SearxngSearch(BASE, transport=t_json, sleep=sleeps.append).search(SearchQuery("w"))
    assert len(t_json.calls) == 1
    assert sleeps == []


@pytest.mark.parametrize("bad", [-1, -0.1, math.nan, math.inf, -math.inf, True, False, "1"])
def test_retry_delay_validation(bad: Any) -> None:
    with pytest.raises(ValueError):
        SearxngSearch(BASE, transport=FakeTransport(ok(hits(0))), retry_delay=bad)


@pytest.mark.parametrize("delay", [0, 0.0, 2])
def test_retry_delay_accepts_zero_and_non_negative(delay: float) -> None:
    t = SequenceTransport([HttpResponse(status=429), ok(hits(1))])
    sleeps: list[float] = []
    out = SearxngSearch(
        BASE,
        transport=t,
        retry_delay=delay,
        sleep=sleeps.append,
    ).search(SearchQuery("w"))
    assert len(out) == 1
    assert len(t.calls) == 2
    assert sleeps == [float(delay)]


def test_from_env_forwards_retry_delay_and_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEARXNG_URL", BASE)
    t = SequenceTransport([HttpResponse(status=503), ok(hits(1))])
    sleeps: list[float] = []
    out = SearxngSearch.from_env(
        transport=t,
        retry_delay=0.75,
        sleep=sleeps.append,
    ).search(SearchQuery("w"))
    assert len(out) == 1
    assert len(t.calls) == 2
    assert sleeps == [0.75]


@pytest.mark.parametrize("bad", [-1, math.nan, math.inf, True])
def test_from_env_retry_delay_validation(monkeypatch: pytest.MonkeyPatch, bad: Any) -> None:
    monkeypatch.setenv("SEARXNG_URL", BASE)
    with pytest.raises(ValueError):
        SearxngSearch.from_env(transport=FakeTransport(ok(hits(0))), retry_delay=bad)
