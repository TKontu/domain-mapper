"""Tests for the Parser adapter protocol and in-memory fake (AD-07)."""

from __future__ import annotations

import dataclasses

import pytest

from adapters.parser import (
    InMemoryParser,
    ParsedDocument,
    ParsedPage,
    ParseError,
    Parser,
)


def html_document() -> ParsedDocument:
    return ParsedDocument(
        markdown="# Heading\n\nBody text.",
        pages=(),
        title="Example page",
        parser="memory",
    )


def pdf_document() -> ParsedDocument:
    return ParsedDocument(
        markdown="Page one\n\nPage two",
        pages=(
            ParsedPage(number=1, markdown="Page one"),
            ParsedPage(number=2, markdown="Page two"),
        ),
        title="Example PDF",
        parser="memory",
    )


def make() -> InMemoryParser:
    return InMemoryParser({"text/html": html_document(), "application/pdf": pdf_document()})


def test_fake_satisfies_protocol() -> None:
    assert isinstance(make(), Parser)

    class NoParse:
        pass

    assert not isinstance(NoParse(), Parser)


def test_html_returns_document_without_pages() -> None:
    parsed = make().parse(b"<h1>Heading</h1>", content_type="text/html", url="https://a.example/")
    assert isinstance(parsed, ParsedDocument)
    assert parsed.markdown.startswith("# Heading")
    assert parsed.pages == ()
    assert parsed.title == "Example page"
    assert parsed.parser == "memory"


def test_pdf_returns_numbered_pages() -> None:
    parsed = make().parse(
        b"%PDF-1.7", content_type="application/pdf", url="https://a.example/f.pdf"
    )
    assert [page.number for page in parsed.pages] == [1, 2]
    assert [page.markdown for page in parsed.pages] == ["Page one", "Page two"]
    assert parsed.markdown == "Page one\n\nPage two"
    assert parsed.title == "Example PDF"


def test_content_type_ignores_parameters_and_case() -> None:
    parser = make()
    assert parser.parse(b"", content_type="TEXT/HTML; charset=UTF-8", url="u") == html_document()
    assert make().parse(b"", content_type="Application/PDF", url="u") == pdf_document()


def test_unsupported_content_type_raises() -> None:
    with pytest.raises(ParseError):
        make().parse(b"", content_type="image/png", url="https://a.example/i.png")
    with pytest.raises(ParseError):
        make().parse(b"", content_type="", url="https://a.example/")
    with pytest.raises(ParseError):
        InMemoryParser({}).parse(b"", content_type="text/html", url="https://a.example/")


@pytest.mark.parametrize(
    "numbers",
    [
        (2, 3),
        (0, 1),
        (1, 1),
        (1, 3),
        (2, 1),
    ],
)
def test_non_contiguous_page_numbers_rejected(numbers: tuple[int, ...]) -> None:
    with pytest.raises(ParseError):
        ParsedDocument(
            markdown="text",
            pages=tuple(ParsedPage(number=n, markdown=f"page {n}") for n in numbers),
            title=None,
            parser="memory",
        )


def test_parse_error_is_value_error() -> None:
    assert issubclass(ParseError, ValueError)


def test_records_frozen() -> None:
    parsed = make().parse(b"", content_type="text/html", url="u")
    with pytest.raises(dataclasses.FrozenInstanceError):
        parsed.markdown = "changed"  # type: ignore[misc]
    page = pdf_document().pages[0]
    with pytest.raises(dataclasses.FrozenInstanceError):
        page.number = 2  # type: ignore[misc]


@pytest.mark.parametrize(
    "pages",
    [
        pytest.param([ParsedPage(number=1, markdown="a")], id="list"),
        pytest.param((p for p in [ParsedPage(number=1, markdown="a")]), id="generator"),
    ],
)
def test_non_tuple_pages_rejected(pages: object) -> None:
    with pytest.raises(ParseError, match="pages must be a tuple"):
        ParsedDocument(markdown="a", pages=pages, title=None, parser="fake")  # type: ignore[arg-type]


def test_tuple_pages_still_construct() -> None:
    assert ParsedDocument(markdown="", pages=(), title=None, parser="fake").pages == ()
    page = ParsedPage(number=1, markdown="a")
    assert ParsedDocument(markdown="a", pages=(page,), title=None, parser="fake").pages == (page,)


@pytest.mark.parametrize(
    "number,markdown",
    [
        pytest.param(True, "x", id="bool-true-number"),
        pytest.param(False, "x", id="bool-false-number"),
        pytest.param(0, "x", id="zero-number"),
        pytest.param(-1, "x", id="negative-number"),
        pytest.param("1", "x", id="str-number"),
        pytest.param(1.0, "x", id="float-number"),
        pytest.param(1, b"bytes", id="bytes-markdown"),
        pytest.param(1, None, id="none-markdown"),
    ],
)
def test_parsed_page_validation(number: object, markdown: object) -> None:
    with pytest.raises(ParseError):
        ParsedPage(number=number, markdown=markdown)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "kwargs",
    [
        pytest.param({"markdown": 123}, id="non-str-markdown"),
        pytest.param({"title": 123}, id="non-str-title"),
        pytest.param({"parser": ""}, id="empty-parser"),
        pytest.param({"parser": "   "}, id="blank-parser"),
        pytest.param({"parser": 123}, id="non-str-parser"),
        pytest.param({"pages": ("not-a-page",)}, id="non-page-element"),
    ],
)
def test_parsed_document_validation(kwargs: dict[str, object]) -> None:
    base: dict[str, object] = {
        "markdown": "hello",
        "pages": (),
        "title": None,
        "parser": "memory",
    }
    base.update(kwargs)
    with pytest.raises(ParseError):
        ParsedDocument(**base)  # type: ignore[arg-type]


def test_parsed_document_rejects_bool_page_number_even_if_bypassed() -> None:
    fake_page = object.__new__(ParsedPage)
    object.__setattr__(fake_page, "number", True)
    object.__setattr__(fake_page, "markdown", "x")
    with pytest.raises(ParseError):
        ParsedDocument(markdown="x", pages=(fake_page,), title=None, parser="memory")


@pytest.mark.parametrize(
    "documents",
    [
        pytest.param([("text/html", html_document())], id="non-mapping"),
        pytest.param({"text/html": "not-a-doc"}, id="non-doc-value"),
        pytest.param({123: html_document()}, id="non-str-content-type"),
    ],
)
def test_in_memory_parser_init_validation(documents: object) -> None:
    with pytest.raises(ParseError):
        InMemoryParser(documents)  # type: ignore[arg-type]


def test_in_memory_parser_parse_validates_body_and_url() -> None:
    parser = make()
    with pytest.raises(ParseError):
        parser.parse("not-bytes", content_type="text/html", url="https://a.example/")  # type: ignore[arg-type]
    with pytest.raises(ParseError):
        parser.parse(b"ok", content_type="text/html", url=123)  # type: ignore[arg-type]
