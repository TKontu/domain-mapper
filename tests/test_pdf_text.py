"""Tests for the in-process text-layer PDF parser (SO-01) and its MinerU fallback."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from adapters.http_transport import make_post_transport
from adapters.mineru import MineruParser
from adapters.parser import ParseError, Parser
from adapters.pdf_text import MIN_CHARS_PER_PAGE, TextLayerParser, TextLayerUnusable
from app.cli import _ParserByType
from core.parse_chunk import parse_and_chunk

URL = "https://a.example.com/doc.pdf"


def make_pdf(*pages: str) -> bytes:
    """A minimal born-digital PDF, one Helvetica text line per page (empty string: no text)."""
    objects: list[bytes] = []
    n = len(pages)
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(n))
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode())
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for i, text in enumerate(pages):
        page = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>"
        )
        objects.append(page.encode())
        safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 10 Tf 20 700 Td ({safe}) Tj ET".encode() if text else b""
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + obj + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)


def words(count: int) -> str:
    """``count`` non-white-space characters of text."""
    return ("abcdefghi " * (count // 9 + 1)).replace(" ", "")[:count]


LONG = "Terms of delivery apply to every order placed with the supplier " * 3


class _Server(ThreadingHTTPServer):
    hits = 0


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def log_message(self, *args: object) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802
        self.rfile.read(int(self.headers["Content-Length"]))
        self.server.hits += 1
        entries = [{"type": "text", "text": "Scanned words", "page_idx": 1}]
        body = json.dumps({"results": {"document": {"content_list": json.dumps(entries)}}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def server() -> Iterator[_Server]:
    httpd = _Server(("127.0.0.1", 0), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


def mineru(server: _Server) -> MineruParser:
    transport = make_post_transport(max_bytes=1_000_000, timeout_s=5)
    return MineruParser(f"http://127.0.0.1:{server.server_address[1]}", transport)


def test_born_digital_pdf_takes_the_text_layer(server: _Server) -> None:
    router = _ParserByType(mineru(server))
    doc = router.parse(make_pdf(LONG, LONG), content_type="application/pdf", url=URL)
    assert doc.parser == "pdf_text"
    assert [p.number for p in doc.pages] == [1, 2]
    assert "Terms of delivery" in doc.pages[0].markdown
    assert server.hits == 0


def test_pdf_without_text_falls_back_to_mineru(server: _Server) -> None:
    router = _ParserByType(mineru(server))
    doc = router.parse(make_pdf("", ""), content_type="application/pdf", url=URL)
    assert doc.parser == "mineru"
    assert server.hits == 1
    assert doc.pages[1].markdown == "Scanned words"


def test_page_numbers_reach_the_chunks() -> None:
    body = make_pdf(LONG, "", LONG + " third")
    chunks = list(
        parse_and_chunk(body, content_type="application/pdf", url=URL, parser=TextLayerParser())
    )
    assert [c.page for c in chunks] == [1, 3]
    assert "third" in chunks[1].text


def test_threshold_edge() -> None:
    parser = TextLayerParser()
    assert isinstance(parser, Parser)
    at = make_pdf(words(MIN_CHARS_PER_PAGE), words(MIN_CHARS_PER_PAGE))
    assert parser.parse(at, content_type="application/pdf", url=URL).parser == "pdf_text"
    below = make_pdf(words(MIN_CHARS_PER_PAGE), words(MIN_CHARS_PER_PAGE - 2))
    with pytest.raises(TextLayerUnusable):
        parser.parse(below, content_type="application/pdf", url=URL)


def test_broken_or_foreign_bodies_are_unusable() -> None:
    parser = TextLayerParser()
    with pytest.raises(TextLayerUnusable):
        parser.parse(b"%PDF-1.4\ngarbage", content_type="application/pdf", url=URL)
    with pytest.raises(ParseError):
        parser.parse(b"<html></html>", content_type="text/html", url=URL)


def test_without_mineru_a_usable_pdf_still_parses() -> None:
    doc = _ParserByType(None).parse(make_pdf(LONG), content_type="application/pdf", url=URL)
    assert doc.parser == "pdf_text"


def test_page_cap_keeps_the_first_pages() -> None:
    doc = TextLayerParser(max_pages=2).parse(
        make_pdf(LONG, LONG, LONG), content_type="application/pdf", url=URL
    )
    assert len(doc.pages) == 2


@pytest.mark.parametrize(
    "kwargs",
    [
        {"min_chars_per_page": True},
        {"min_chars_per_page": False},
        {"min_chars_per_page": 1.5},
        {"min_chars_per_page": 0},
        {"max_pages": True},
        {"max_pages": 2.5},
        {"max_pages": -1},
        {"max_bytes": True},
        {"max_bytes": 100.0},
        {"max_bytes": 0},
    ],
)
def test_constructor_rejects_bool_float_and_non_positive(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        TextLayerParser(**kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_content_type", [None, 123, b"application/pdf"])
def test_parse_rejects_non_str_content_type(bad_content_type: object) -> None:
    parser = TextLayerParser()
    with pytest.raises(ParseError) as exc_info:
        parser.parse(make_pdf(LONG), content_type=bad_content_type, url=URL)  # type: ignore[arg-type]
    assert type(exc_info.value) is ParseError


@pytest.mark.parametrize("bad_body", [None, "pdf", 123, bytearray(b"%PDF-1.4")])
def test_parse_rejects_non_bytes_body(bad_body: object) -> None:
    parser = TextLayerParser()
    with pytest.raises(ParseError) as exc_info:
        parser.parse(bad_body, content_type="application/pdf", url=URL)  # type: ignore[arg-type]
    assert type(exc_info.value) is ParseError
