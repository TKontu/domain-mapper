"""Tests for the MinerU parser client (SO-01) against a fake ``mineru-api`` server."""

from __future__ import annotations

import json
import math
import threading
from collections.abc import Iterator, Mapping
from email import message_from_bytes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from adapters.http_transport import make_post_transport
from adapters.mineru import (
    DEFAULT_RETRY_DELAY_SECONDS,
    MAX_RESPONSE_BYTES,
    TRANSIENT_STATUSES,
    MineruError,
    MineruParser,
)
from adapters.parser import Parser
from core.parse_chunk import parse_and_chunk

PDF = b"%PDF-1.7\r\n--x\r\n\x00\xff"
URL = "https://a.example.com/secret-name.pdf"


class _Server(ThreadingHTTPServer):
    status = 200
    reply: Any = None
    requests: list[tuple[str, dict[str, bytes], str | None]]


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def log_message(self, *args: object) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        head = f"Content-Type: {self.headers['Content-Type']}\r\n\r\n".encode()
        parts: dict[str, bytes] = {}
        filename = None
        for part in message_from_bytes(head + raw).get_payload():  # type: ignore[union-attr]
            name = part.get_param("name", header="content-disposition")
            parts[name] = part.get_payload(decode=True)
            filename = part.get_filename() or filename
        self.server.requests.append((self.path, parts, filename))
        body = self.server.reply
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(self.server.status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def server() -> Iterator[_Server]:
    httpd = _Server(("127.0.0.1", 0), _Handler)
    httpd.requests = []
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


def content(*entries: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": "completed",
        "version": "3.4.5",
        "results": {"document": {"content_list": json.dumps(list(entries))}},
    }


def base(server: _Server) -> str:
    return f"http://127.0.0.1:{server.server_address[1]}"


def parser(server: _Server, **kwargs: int) -> MineruParser:
    transport = make_post_transport(max_bytes=1_000_000, timeout_s=5)
    return MineruParser(base(server) + "/", transport, **kwargs)


def parse(client: MineruParser, body: bytes = PDF, ctype: str = "application/pdf") -> Any:
    return client.parse(body, content_type=ctype, url=URL)


def test_request_shape(server: _Server) -> None:
    server.reply = content({"type": "text", "text": "Hello", "page_idx": 0})
    client = parser(server, max_pages=7)
    assert isinstance(client, Parser)
    parse(client)
    path, parts, filename = server.requests[0]
    assert path == "/file_parse"
    assert parts["files"] == PDF
    assert filename == "document.pdf"  # the source address is not sent
    assert parts["return_content_list"] == b"true"
    assert parts["return_md"] == b"false"
    assert parts["image_analysis"] == b"false"
    assert (parts["start_page_id"], parts["end_page_id"]) == (b"0", b"7")


def test_pages_are_one_based_contiguous_and_empty_where_nothing_was_found(
    server: _Server,
) -> None:
    server.reply = content(
        {"type": "text", "text": "Title", "text_level": 1, "page_idx": 0},
        {"type": "header", "text": "running header", "page_idx": 0},
        {"type": "page_number", "text": "3", "page_idx": 2},
        {"type": "list", "list_items": ["one", "two"], "page_idx": 2},
        {"type": "text", "text": "Body\u0000 text", "page_idx": 2},
        {"type": "image", "content": "model words", "image_caption": ["Fig. 1"], "page_idx": 2},
    )
    document = parse(parser(server))
    assert [(p.number, p.markdown) for p in document.pages] == [
        (1, "# Title"),
        (2, ""),
        (3, "- one\n- two\n\nBody text\n\nFig. 1"),
    ]
    assert document.parser == "mineru"


def test_tables_stay_tables_with_spans_filled(server: _Server) -> None:
    html = (
        '<html><body><table><tr><td rowspan="2">Site</td><td colspan="2">Share | part</td></tr>'
        "<tr><td>A</td><td>B</td></tr><tr><td>North</td><td>1</td></tr></table></body></html>"
    )
    server.reply = content(
        {
            "type": "table",
            "table_caption": ["Table 1"],
            "table_body": html,
            "table_footnote": ["note"],
            "page_idx": 0,
        }
    )
    assert parse(parser(server)).pages[0].markdown == (
        "Table 1\n\n"
        "| Site | Share \\| part | Share \\| part |\n"
        "| --- | --- | --- |\n"
        "| Site | A | B |\n"
        "| North | 1 |  |\n\n"
        "note"
    )


def test_huge_spans_are_bounded(server: _Server) -> None:
    cell = '<td colspan="99999999" rowspan="99999999">x</td>'
    server.reply = content(
        {"type": "table", "table_body": f"<table><tr>{cell * 50}</tr></table>", "page_idx": 0}
    )
    assert len(parse(parser(server)).pages[0].markdown) < 1_000_000


def test_page_numbers_reach_the_chunks(server: _Server) -> None:
    server.reply = content(
        {"type": "text", "text": "First page words", "page_idx": 0},
        {"type": "text", "text": "Third page words", "page_idx": 2},
    )
    chunks = parse_and_chunk(PDF, content_type="application/pdf", url=URL, parser=parser(server))
    assert [(c.page, c.text) for c in chunks] == [(1, "First page words"), (3, "Third page words")]


def test_pages_over_the_cap_are_dropped_with_a_warning(
    server: _Server, caplog: pytest.LogCaptureFixture
) -> None:
    server.reply = content(
        {"type": "text", "text": "kept", "page_idx": 0},
        {"type": "text", "text": "over", "page_idx": 1},
        {"type": "text", "text": "far over", "page_idx": 10**9},
    )
    assert [p.markdown for p in parse(parser(server, max_pages=1)).pages] == ["kept"]
    assert "more than 1 pages" in caplog.text


def test_input_caps_and_type_are_checked_before_the_request(server: _Server) -> None:
    for client, body, ctype in (
        (parser(server, max_bytes=5), PDF, "application/pdf"),
        (parser(server), b"<html>", "application/pdf"),
        (parser(server), PDF, "text/html"),
    ):
        with pytest.raises(MineruError):
            parse(client, body, ctype)
    assert server.requests == []


@pytest.mark.parametrize(
    "reply",
    [
        b"not json",
        b"[" * 100_000,
        [],
        {},
        {"results": {}},
        {"results": {"document": {"content_list": None}}},
        {"results": {"document": {"content_list": "{}"}}},
        {"results": {"document": {"content_list": "[1]"}}},
        {"results": {"document": {"content_list": '[{"type": "text", "page_idx": -1}]'}}},
        {"results": {"document": {"content_list": '[{"type": "text"}]'}}},
        b"x" * 1_000_001,
    ],
)
def test_bad_replies_raise_and_hide_the_server(server: _Server, reply: Any) -> None:
    server.reply = reply
    with pytest.raises(MineruError) as caught:
        parse(parser(server))
    assert "127.0.0.1" not in str(caught.value)


def test_error_status_and_dead_server(server: _Server) -> None:
    server.status, server.reply = 409, {"error": "failed"}
    with pytest.raises(MineruError, match="HTTP 409"):
        parse(parser(server))

    def dead(url: str, body: bytes, headers: object) -> tuple[int, bytes]:
        raise OSError(f"cannot reach {url}")

    with pytest.raises(MineruError) as caught:
        parse(MineruParser("http://mineru.invalid", dead))
    assert "mineru.invalid" not in str(caught.value)


def test_from_env_and_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    transport = make_post_transport(max_bytes=10, timeout_s=1)
    monkeypatch.delenv("MINERU_URL", raising=False)
    with pytest.raises(ValueError, match="MINERU_URL is not set"):
        MineruParser.from_env(transport)
    monkeypatch.setenv("MINERU_URL", "ftp://hidden.invalid")
    with pytest.raises(ValueError) as caught:
        MineruParser.from_env(transport)
    assert "hidden" not in str(caught.value)
    monkeypatch.setenv("MINERU_URL", "http://hidden.invalid")
    assert "hidden.invalid" not in repr(MineruParser.from_env(transport))


def test_public_constants() -> None:
    assert MAX_RESPONSE_BYTES == 32 * 1024 * 1024
    assert DEFAULT_RETRY_DELAY_SECONDS == 1.0
    assert TRANSIENT_STATUSES == frozenset({408, 429, 500, 502, 503, 504})


def test_max_response_bytes_enforced_without_retry_or_url_leak() -> None:
    payload = json.dumps(content({"type": "text", "text": "Hello", "page_idx": 0})).encode()
    calls = 0
    sleeps: list[float] = []

    def fake_transport(url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        nonlocal calls
        calls += 1
        return 200, payload

    # Exact cap succeeds
    client_ok = MineruParser(
        "http://secret-mineru.invalid",
        fake_transport,
        max_response_bytes=len(payload),
        sleep=sleeps.append,
    )
    doc = parse(client_ok)
    assert doc.pages[0].markdown == "Hello"
    assert calls == 1
    assert sleeps == []

    # 1 byte over cap raises MineruError, hides URL, and does not retry
    calls = 0
    client_small = MineruParser(
        "http://secret-mineru.invalid",
        fake_transport,
        max_response_bytes=len(payload) - 1,
        sleep=sleeps.append,
    )
    with pytest.raises(MineruError, match=f"response exceeds {len(payload) - 1} bytes") as caught:
        parse(client_small)
    assert "secret-mineru.invalid" not in str(caught.value)
    assert calls == 1
    assert sleeps == []


@pytest.mark.parametrize("status", sorted(TRANSIENT_STATUSES))
def test_transient_status_retries_once_and_succeeds(status: int) -> None:
    payload = json.dumps(content({"type": "text", "text": "Recovered", "page_idx": 0})).encode()
    responses = [(status, b"busy"), (200, payload)]
    calls = 0
    sleeps: list[float] = []

    def fake_transport(url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        nonlocal calls
        result = responses[calls]
        calls += 1
        return result

    client = MineruParser(
        "http://mineru.invalid",
        fake_transport,
        retry_delay=0.25,
        sleep=sleeps.append,
    )
    doc = parse(client)
    assert doc.pages[0].markdown == "Recovered"
    assert calls == 2
    assert sleeps == [0.25]


@pytest.mark.parametrize("status", sorted(TRANSIENT_STATUSES))
def test_transient_status_fails_after_two_attempts(status: int) -> None:
    calls = 0
    sleeps: list[float] = []

    def fake_transport(url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        nonlocal calls
        calls += 1
        return status, b"still failing"

    client = MineruParser(
        "http://mineru.invalid",
        fake_transport,
        retry_delay=0.5,
        sleep=sleeps.append,
    )
    with pytest.raises(MineruError, match=f"HTTP {status}"):
        parse(client)
    assert calls == 2
    assert sleeps == [0.5]


@pytest.mark.parametrize("status", [400, 404, 422])
def test_non_transient_4xx_does_not_retry(status: int) -> None:
    calls = 0
    sleeps: list[float] = []

    def fake_transport(url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        nonlocal calls
        calls += 1
        return status, b"bad request"

    client = MineruParser(
        "http://mineru.invalid",
        fake_transport,
        retry_delay=0.5,
        sleep=sleeps.append,
    )
    with pytest.raises(MineruError, match=f"HTTP {status}"):
        parse(client)
    assert calls == 1
    assert sleeps == []


def test_transport_exception_and_invalid_json_do_not_retry() -> None:
    calls = 0
    sleeps: list[float] = []

    def failing_transport(url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        nonlocal calls
        calls += 1
        raise OSError("connection refused")

    client = MineruParser(
        "http://mineru.invalid",
        failing_transport,
        retry_delay=0.5,
        sleep=sleeps.append,
    )
    with pytest.raises(MineruError, match="OSError"):
        parse(client)
    assert calls == 1
    assert sleeps == []

    calls = 0

    def bad_json_transport(url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        nonlocal calls
        calls += 1
        return 200, b"not json"

    client_json = MineruParser(
        "http://mineru.invalid",
        bad_json_transport,
        retry_delay=0.5,
        sleep=sleeps.append,
    )
    with pytest.raises(MineruError, match="no content list"):
        parse(client_json)
    assert calls == 1
    assert sleeps == []


@pytest.mark.parametrize("param", ["max_bytes", "max_pages", "max_response_bytes"])
@pytest.mark.parametrize("bad_value", [True, False, 0, -1, 1.5, "10"])
def test_positive_int_params_rejected(param: str, bad_value: Any) -> None:
    def noop(url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        return 200, b""

    with pytest.raises(ValueError):
        MineruParser("http://mineru.invalid", noop, **{param: bad_value})


@pytest.mark.parametrize("bad_delay", [True, False, -0.1, math.nan, math.inf, -math.inf, "1"])
def test_retry_delay_validation_rejects_bad_values(bad_delay: Any) -> None:
    def noop(url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        return 200, b""

    with pytest.raises(ValueError):
        MineruParser("http://mineru.invalid", noop, retry_delay=bad_delay)


def test_from_env_forwards_hardening_options(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = json.dumps(content({"type": "text", "text": "Ok", "page_idx": 0})).encode()
    responses = [(503, b"retry"), (200, payload)]
    calls = 0
    sleeps: list[float] = []

    def fake_transport(url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        nonlocal calls
        result = responses[calls]
        calls += 1
        return result

    monkeypatch.setenv("MINERU_URL", "http://mineru.invalid")
    client = MineruParser.from_env(
        fake_transport,
        max_response_bytes=len(payload),
        retry_delay=0.125,
        sleep=sleeps.append,
    )
    assert parse(client).pages[0].markdown == "Ok"
    assert calls == 2
    assert sleeps == [0.125]

    calls = 0
    responses[:] = [(200, payload)]
    client_tight = MineruParser.from_env(
        fake_transport,
        max_response_bytes=len(payload) - 1,
        retry_delay=0.0,
        sleep=sleeps.append,
    )
    with pytest.raises(MineruError, match=f"response exceeds {len(payload) - 1} bytes"):
        parse(client_tight)
