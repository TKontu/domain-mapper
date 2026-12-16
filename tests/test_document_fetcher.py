"""Tests for the direct document fetcher (SO-01). Local ``http.server`` on 127.0.0.1 only."""

from __future__ import annotations

import http.client
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import pytest

from adapters import document_fetcher
from adapters.crawl_policy import RefusalFetcher, RefusedHosts, SiteRefusedError
from adapters.document_fetcher import DocumentFetcher, DocumentSkippedError, PageFetcher
from adapters.fetcher import Fetcher, FetchError, TransientFetchError
from adapters.html_parser import HtmlParser

PDF = b"%PDF-1.7\n\x00\xff\xfe binary \x80 body"
HOST = "http://docs.example.com"
OTHER_HOST = "http://challenge.example.com"
CHALLENGE = (
    b"<!DOCTYPE html><html><head><title>Just a moment...</title></head><body>"
    b"<script>(function(){window._cf_chl_opt = {cvId: '3'};})();</script></body></html>"
)


class _Handler(BaseHTTPRequestHandler):
    seen: list[tuple[str, str | None]] = []
    sent = 0

    def log_message(self, *args: object) -> None:
        pass

    def do_GET(self) -> None:  # noqa: N802
        _Handler.seen.append((self.path, self.headers["User-Agent"]))
        redirects = {
            "/moved.pdf": "/a.pdf",
            "/hop1.pdf": "/moved.pdf",
            "/off.pdf": "http://other.invalid/a.pdf",
            "/inside.pdf": f"http://127.0.0.1:{self.server.server_address[1]}/a.pdf",
            "/file.pdf": "file:///etc/hostname",
            "/loop.pdf": "/loop.pdf",
            "/to-challenge.pdf": f"{OTHER_HOST}/challenge-html.pdf",
        }
        if self.path in redirects:
            self.send_response(302)
            self.send_header("Location", redirects[self.path])
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path == "/html.pdf":
            self._send(b"<html>not found</html>", "text/html")
        elif self.path == "/meta-charset":
            self._send(b'<html><meta charset="ISO-8859-1"><p>k\xe4ytt\xf6</p></html>', "text/html")
        elif self.path == "/lying.pdf":
            self._send(b"<html>not found</html>", "application/pdf")
        elif self.path == "/typed-html.pdf":
            self._send(PDF, "text/html")
        elif self.path == "/octet.pdf":
            self._send(PDF, "application/octet-stream")
        elif self.path == "/missing.pdf":
            self.send_error(404)
        elif self.path == "/503-challenge":
            self._send(CHALLENGE, "text/html", status=503)
        elif self.path == "/503-plain":
            self._send(b"<html><body>Service Unavailable</body></html>", "text/html", status=503)
        elif self.path == "/503-endless":
            self.send_response(503)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            try:
                for _ in range(2000):
                    self.wfile.write(b"x" * 65536)
                    _Handler.sent += 65536
            except OSError:
                pass
        elif self.path == "/challenge-html.pdf":
            self._send(CHALLENGE, "text/html")
        elif self.path == "/challenge-lying.pdf":
            self._send(CHALLENGE, "application/pdf")
        elif self.path == "/challenge-late.pdf":
            self._send(b"<!-- " + b"x" * 2048 + b" -->" + CHALLENGE, "application/pdf")
        elif self.path == "/short.pdf":
            self._send(PDF, "application/pdf", length=len(PDF) + 10)
        elif self.path == "/endless.pdf":  # no Content-Length: only the read cap can stop it
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.end_headers()
            try:
                self.wfile.write(PDF)
                for _ in range(2000):
                    self.wfile.write(b"x" * 65536)
                    _Handler.sent += 65536
            except OSError:
                pass
        else:
            self._send(PDF, "application/pdf; charset=binary")

    def _send(
        self, body: bytes, ctype: str, length: int | None = None, *, status: int = 200
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body) if length is None else length))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(autouse=True)
def server() -> Iterator[None]:
    """``docs.example.com`` answers from a loopback server; other names resolve for real."""
    _Handler.seen, _Handler.sent = [], 0
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    real = document_fetcher._public_addresses

    def addresses(host: str, port: int) -> list[tuple[str, int]]:
        if host in ("docs.example.com", "challenge.example.com"):
            return [("127.0.0.1", httpd.server_address[1])]
        return real(host, port)

    with mock.patch.object(document_fetcher, "_public_addresses", addresses):
        yield
    httpd.shutdown()
    httpd.server_close()


def fetcher(accept: bool = True, max_bytes: int = 1000) -> DocumentFetcher:
    return DocumentFetcher(
        user_agent="agent/1", accept_redirect=lambda url: accept, max_bytes=max_bytes
    )


def reason(path: str, **kwargs: object) -> str:
    with pytest.raises(DocumentSkippedError) as caught:
        fetcher(**kwargs).fetch(HOST + path)  # type: ignore[arg-type]
    return caught.value.reason


def test_returns_the_exact_bytes_with_the_user_agent() -> None:
    client = fetcher()
    assert isinstance(client, Fetcher)
    result = client.fetch(f"{HOST}/a.pdf")
    assert (result.body_bytes, result.status) == (PDF, 200)
    assert result.content_type == "application/pdf"
    assert result.final_url == f"{HOST}/a.pdf"
    assert _Handler.seen == [("/a.pdf", "agent/1")]


def test_path_with_spaces_and_letters_is_percent_encoded_once() -> None:
    fetcher().fetch(f"{HOST}/my file%20ä.pdf")
    assert _Handler.seen[0][0] == "/my%20file%20%C3%A4.pdf"


def test_generic_binary_type_with_pdf_magic_is_stored_as_pdf() -> None:
    assert fetcher().fetch(f"{HOST}/octet.pdf").content_type == "application/pdf"


@pytest.mark.parametrize("path", ["/html.pdf", "/lying.pdf", "/typed-html.pdf"])
def test_a_body_that_is_not_a_pdf_is_skipped(path: str) -> None:
    assert reason(path) == "not_pdf"


def test_non_2xx_is_returned_as_its_status() -> None:
    assert fetcher().fetch(f"{HOST}/missing.pdf").status == 404


def test_oversized_body_stops_at_the_cap() -> None:
    assert reason("/endless.pdf", max_bytes=100_000) == "too_large"
    assert _Handler.sent < 2000 * 65536


def test_declared_oversize_is_skipped() -> None:
    assert reason("/a.pdf", max_bytes=5) == "too_large"


def test_truncated_body_is_transient() -> None:
    with pytest.raises(TransientFetchError):
        fetcher().fetch(f"{HOST}/short.pdf")


def test_accepted_redirect_is_followed_and_names_the_final_url() -> None:
    result = fetcher().fetch(f"{HOST}/moved.pdf")
    assert (result.final_url, result.body_bytes) == (f"{HOST}/a.pdf", PDF)


def test_refused_redirects_are_not_requested() -> None:
    assert reason("/off.pdf", accept=False) == "redirect_refused"
    assert reason("/file.pdf") == "redirect_refused"
    assert reason("/loop.pdf") == "redirect_refused"
    assert not [path for path, _ in _Handler.seen if path == "/a.pdf"]


def test_private_address_is_never_connected() -> None:
    # Even when the caller accepts the host: the address decides.
    assert reason("/inside.pdf") == "private_address"
    assert [path for path, _ in _Handler.seen] == ["/inside.pdf"]


@pytest.mark.parametrize(
    "address", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "::ffff:127.0.0.1", "0.0.0.0"]
)
def test_non_public_addresses(address: str) -> None:
    with pytest.raises(DocumentSkippedError):
        document_fetcher._check_public(address)


def test_public_address_passes() -> None:
    document_fetcher._check_public("93.184.216.34")


def test_a_page_is_fetched_with_the_user_agent_and_keeps_its_type() -> None:
    client = PageFetcher(user_agent="agent/1", accept_redirect=lambda url: True, max_bytes=1000)
    assert isinstance(client, Fetcher)
    result = client.fetch(f"{HOST}/html.pdf")
    assert (result.status, result.content_type) == (200, "text/html")
    assert result.body_bytes == b"<html>not found</html>"
    assert _Handler.seen == [("/html.pdf", "agent/1")]


def test_a_page_fetch_skips_other_types_and_oversized_bodies() -> None:
    def skipped(path: str, max_bytes: int) -> str:
        client = PageFetcher(user_agent="a", accept_redirect=lambda url: True, max_bytes=max_bytes)
        with pytest.raises(DocumentSkippedError) as caught:
            client.fetch(HOST + path)
        return caught.value.reason

    assert skipped("/a.pdf", 1000) == "not_html"
    assert skipped("/html.pdf", 5) == "too_large"


def test_a_page_that_names_its_charset_only_inside_gets_it_in_the_type() -> None:
    client = PageFetcher(user_agent="a", accept_redirect=lambda url: True)
    result = client.fetch(f"{HOST}/meta-charset")
    assert result.content_type == "text/html; charset=iso8859-1"
    page = HtmlParser().parse(
        result.body_bytes, content_type=result.content_type, url=result.final_url
    )
    assert "k\u00e4ytt\u00f6" in page.markdown


@pytest.mark.parametrize("cls", [PageFetcher, DocumentFetcher])
def test_5xx_challenge_ends_host_through_refusal_fetcher(cls: type[DocumentFetcher]) -> None:
    refused = RefusedHosts()
    inner = cls(user_agent="agent/1", accept_redirect=lambda url: True, max_bytes=10_000)
    client = RefusalFetcher(inner, refused)
    with pytest.raises(SiteRefusedError, match="^challenge=cloudflare$"):
        client.fetch(f"{HOST}/503-challenge")
    assert refused.reason(HOST) == "challenge=cloudflare"
    with pytest.raises(SiteRefusedError, match="^challenge=cloudflare$"):
        client.fetch(f"{HOST}/a.pdf")
    assert len(_Handler.seen) == 1


@pytest.mark.parametrize("cls", [PageFetcher, DocumentFetcher])
def test_5xx_non_challenge_returns_empty_body_and_does_not_end_host(
    cls: type[DocumentFetcher],
) -> None:
    refused = RefusedHosts()
    inner = cls(user_agent="agent/1", accept_redirect=lambda url: True, max_bytes=10_000)
    client = RefusalFetcher(inner, refused)
    result = client.fetch(f"{HOST}/503-plain")
    assert (result.final_url, result.status, result.content_type, result.body_bytes) == (
        f"{HOST}/503-plain",
        503,
        "",
        b"",
    )
    assert refused.reason(HOST) is None


@pytest.mark.parametrize("cls", [PageFetcher, DocumentFetcher])
def test_5xx_oversized_body_stops_early_and_does_not_end_host(
    cls: type[DocumentFetcher],
) -> None:
    refused = RefusedHosts()
    inner = cls(user_agent="agent/1", accept_redirect=lambda url: True, max_bytes=1024 * 1024)
    client = RefusalFetcher(inner, refused)
    result = client.fetch(f"{HOST}/503-endless")
    assert (result.final_url, result.status, result.content_type, result.body_bytes) == (
        f"{HOST}/503-endless",
        503,
        "",
        b"",
    )
    assert _Handler.sent < 2000 * 65536
    assert refused.reason(HOST) is None


@pytest.mark.parametrize(
    "path", ["/challenge-html.pdf", "/challenge-lying.pdf", "/challenge-late.pdf"]
)
def test_200_challenge_in_place_of_pdf_raises_site_refused(path: str) -> None:
    direct = fetcher(max_bytes=10_000)
    with pytest.raises(SiteRefusedError, match="^challenge=cloudflare$") as caught:
        direct.fetch(HOST + path)
    assert caught.value.final_url == HOST + path

    _Handler.seen.clear()
    refused = RefusedHosts()
    client = RefusalFetcher(fetcher(max_bytes=10_000), refused)
    with pytest.raises(SiteRefusedError, match="^challenge=cloudflare$"):
        client.fetch(HOST + path)
    assert refused.reason(HOST) == "challenge=cloudflare"
    with pytest.raises(SiteRefusedError, match="^challenge=cloudflare$"):
        client.fetch(f"{HOST}/a.pdf")
    assert len(_Handler.seen) == 1


def test_200_challenge_after_redirect_ends_only_answering_host() -> None:
    refused = RefusedHosts()
    client = RefusalFetcher(fetcher(max_bytes=10_000), refused)
    with pytest.raises(SiteRefusedError, match="^challenge=cloudflare$"):
        client.fetch(f"{HOST}/to-challenge.pdf")
    assert refused.reason(OTHER_HOST) == "challenge=cloudflare"
    assert refused.reason(HOST) is None


def test_200_non_challenge_html_in_place_of_pdf_still_skips_without_ending_host() -> None:
    refused = RefusedHosts()
    client = RefusalFetcher(fetcher(max_bytes=10_000), refused)
    with pytest.raises(DocumentSkippedError) as caught:
        client.fetch(f"{HOST}/html.pdf")
    assert caught.value.reason == "not_pdf"
    assert refused.reason(HOST) is None


@pytest.mark.parametrize("exc", [TimeoutError("timed out"), http.client.IncompleteRead(b"partial")])
def test_peek_challenge_transport_error_falls_back_cleanly(exc: Exception) -> None:
    def failing_read1(self: http.client.HTTPResponse, n: int = -1) -> bytes:
        raise exc

    refused = RefusedHosts()
    client = RefusalFetcher(fetcher(max_bytes=10_000), refused)
    with mock.patch.object(http.client.HTTPResponse, "read1", failing_read1):
        result = client.fetch(f"{HOST}/503-plain")
        assert (result.final_url, result.status, result.content_type, result.body_bytes) == (
            f"{HOST}/503-plain",
            503,
            "",
            b"",
        )
        with pytest.raises(DocumentSkippedError) as caught:
            client.fetch(f"{HOST}/html.pdf")
        assert caught.value.reason == "not_pdf"
    assert refused.reason(HOST) is None


def test_peek_challenge_past_deadline_does_not_read() -> None:
    called = False

    class FakeResponse:
        length: int | None = None

        def read1(self, n: int = -1) -> bytes:
            nonlocal called
            called = True
            return b"x"

    client = fetcher(max_bytes=10_000)
    assert client._peek_challenge(FakeResponse(), deadline=0.0) == b""  # type: ignore[arg-type]
    assert not called


@pytest.mark.parametrize("cls", [DocumentFetcher, PageFetcher])
def test_init_rejects_invalid_max_bytes(cls: type[DocumentFetcher]) -> None:
    for bad_max_bytes in (0, -1, True, False, 1.5, "100"):
        with pytest.raises(ValueError, match="max_bytes"):
            cls(user_agent="agent/1", accept_redirect=lambda url: False, max_bytes=bad_max_bytes)  # type: ignore[arg-type]


@pytest.mark.parametrize("cls", [DocumentFetcher, PageFetcher])
def test_init_rejects_invalid_user_agent(cls: type[DocumentFetcher]) -> None:
    for bad_user_agent in (
        "",
        "   ",
        "\t",
        "agent\r\nX-Bad: 1",
        "agent\nfoo",
        "agent\rfoo",
        None,
        123,
    ):
        with pytest.raises(ValueError, match="user_agent"):
            cls(user_agent=bad_user_agent, accept_redirect=lambda url: False)  # type: ignore[arg-type]


def test_init_rejects_invalid_max_redirects() -> None:
    for bad_redirects in (-1, True, False, 1.5, "2"):
        with pytest.raises(ValueError, match="max_redirects"):
            DocumentFetcher(
                user_agent="agent/1",
                accept_redirect=lambda url: False,
                max_redirects=bad_redirects,  # type: ignore[arg-type]
            )


@pytest.mark.parametrize("param", ["read_timeout", "total_timeout"])
def test_init_rejects_invalid_timeouts(param: str) -> None:
    for bad_timeout in (
        0,
        0.0,
        -1,
        -0.5,
        float("nan"),
        float("inf"),
        float("-inf"),
        True,
        False,
        "5",
    ):
        kwargs: dict[str, object] = {
            "user_agent": "agent/1",
            "accept_redirect": lambda url: False,
            param: bad_timeout,
        }
        with pytest.raises(ValueError, match=param):
            DocumentFetcher(**kwargs)  # type: ignore[arg-type]


def test_connection_uses_configured_read_timeout() -> None:
    http_conn = document_fetcher._connection("http", "docs.example.com", None, timeout=7.5)
    https_conn = document_fetcher._connection("https", "docs.example.com", None, timeout=7.5)
    assert http_conn.timeout == 7.5
    assert https_conn.timeout == 7.5

    seen_timeouts: list[float] = []
    real_connection = document_fetcher._connection

    def capture_connection(
        scheme: str, host: str, port: int | None, timeout: float = document_fetcher._READ_TIMEOUT_S
    ) -> http.client.HTTPConnection:
        seen_timeouts.append(timeout)
        return real_connection(scheme, host, port, timeout=timeout)

    client = DocumentFetcher(
        user_agent="agent/1", accept_redirect=lambda url: True, read_timeout=4.25
    )
    with mock.patch.object(document_fetcher, "_connection", capture_connection):
        result = client.fetch(f"{HOST}/a.pdf")
    assert result.status == 200
    assert seen_timeouts == [4.25]


def test_configurable_max_redirects_bounds_hops() -> None:
    no_redirects = DocumentFetcher(
        user_agent="agent/1", accept_redirect=lambda url: True, max_redirects=0
    )
    with pytest.raises(DocumentSkippedError) as caught:
        no_redirects.fetch(f"{HOST}/moved.pdf")
    assert caught.value.reason == "redirect_refused"
    assert [path for path, _ in _Handler.seen] == ["/moved.pdf"]

    _Handler.seen.clear()
    one_redirect = DocumentFetcher(
        user_agent="agent/1", accept_redirect=lambda url: True, max_redirects=1
    )
    assert one_redirect.fetch(f"{HOST}/moved.pdf").final_url == f"{HOST}/a.pdf"
    with pytest.raises(DocumentSkippedError) as caught_two:
        one_redirect.fetch(f"{HOST}/hop1.pdf")
    assert caught_two.value.reason == "redirect_refused"


def test_configurable_total_timeout_is_used_for_deadline() -> None:
    client = DocumentFetcher(
        user_agent="agent/1", accept_redirect=lambda url: True, total_timeout=2.5
    )
    with (
        mock.patch.object(document_fetcher.time, "monotonic", side_effect=[100.0, 102.6]),
        pytest.raises(TransientFetchError, match="document took too long"),
    ):
        client.fetch(f"{HOST}/a.pdf")


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://user:pass@docs.example.com/a.pdf",
        "http://user@docs.example.com/a.pdf",
        f"{HOST}/a.pdf\r\nX-Inject: 1",
        f"{HOST}/a.pdf\nfoo",
        f"{HOST}/a.pdf\rfoo",
    ],
)
def test_initial_url_rejects_credentials_and_crlf(bad_url: str) -> None:
    with pytest.raises(FetchError):
        fetcher().fetch(bad_url)
    assert _Handler.seen == []


@pytest.mark.parametrize(
    "bad_location",
    ["/next.pdf\r\nX-Inject: 1", "/next.pdf\nfoo", "/next.pdf\rfoo"],
)
def test_redirect_target_rejects_crlf(bad_location: str) -> None:
    with pytest.raises(DocumentSkippedError) as caught:
        DocumentFetcher._redirect_target(f"{HOST}/start.pdf", bad_location)
    assert caught.value.reason == "redirect_refused"


def test_read_past_deadline_does_not_call_read1() -> None:
    called = False

    class FakeResponse:
        length: int | None = None

        def read1(self, n: int = -1) -> bytes:
            nonlocal called
            called = True
            return PDF

    client = fetcher(max_bytes=1000)
    with pytest.raises(TransientFetchError, match="document took too long"):
        client._read(f"{HOST}/a.pdf", FakeResponse(), deadline=0.0)  # type: ignore[arg-type]
    assert not called


def test_read_bounds_read1_requests_to_exact_cap() -> None:
    requested: list[int] = []
    exact_body = PDF + b"x" * (50 - len(PDF))
    chunks = iter([exact_body[:30], exact_body[30:], b""])

    class FakeResponse:
        length: int | None = None

        def read1(self, n: int = -1) -> bytes:
            requested.append(n)
            return next(chunks)

    client = fetcher(max_bytes=50)
    body = client._read(f"{HOST}/a.pdf", FakeResponse(), deadline=1e12)  # type: ignore[arg-type]
    assert body == exact_body
    assert requested == [51, 21, 1]

    overflow_requested: list[int] = []
    overflow_chunks = iter([exact_body, b"!"])

    class OverflowResponse:
        length: int | None = None

        def read1(self, n: int = -1) -> bytes:
            overflow_requested.append(n)
            return next(overflow_chunks)

    with pytest.raises(DocumentSkippedError) as caught:
        client._read(f"{HOST}/a.pdf", OverflowResponse(), deadline=1e12)  # type: ignore[arg-type]
    assert caught.value.reason == "too_large"
    assert overflow_requested == [51, 1]
