"""Tests for the stdlib HTML to Markdown parser (AD-10)."""

from __future__ import annotations

import sys
from types import FrameType
from typing import Any

import pytest

from adapters import html_parser
from adapters.html_parser import HtmlParser
from adapters.parser import ParsedDocument, ParseError, Parser
from core.parse_chunk import parse_and_chunk

URL = "https://example.test/page"
HTML = "text/html"


def parse(
    body: bytes, content_type: str = HTML, *, parser: HtmlParser | None = None
) -> ParsedDocument:
    return (parser or HtmlParser()).parse(body, content_type=content_type, url=URL)


def test_html_parser_satisfies_protocol() -> None:
    assert isinstance(HtmlParser(), Parser)

    class NoParse:
        pass

    assert not isinstance(NoParse(), Parser)


def test_empty_body_yields_empty_markdown() -> None:
    parsed = parse(b"")
    assert parsed.markdown == ""
    assert parsed.pages == ()
    assert parsed.title is None
    assert parsed.parser == "html"


def test_headings_h1_to_h6_become_atx() -> None:
    body = b"<h1>One</h1><h2>Two</h2><h3>Three</h3><h4>Four</h4><h5>Five</h5><h6>Six</h6>"
    assert parse(body).markdown == (
        "# One\n\n## Two\n\n### Three\n\n#### Four\n\n##### Five\n\n###### Six"
    )


def test_heading_markup_inside_is_collapsed_to_text() -> None:
    body = b"<h2>  A <em>mixed</em>   heading </h2>"
    assert parse(body).markdown == "## A mixed heading"


def test_paragraphs_are_blank_line_separated() -> None:
    body = b"<p>First   paragraph</p><p>Second\nparagraph</p>"
    assert parse(body).markdown == "First paragraph\n\nSecond paragraph"


def test_whitespace_and_newlines_collapse() -> None:
    body = b"<div>\n  alpha \t beta\n  gamma\n</div>"
    assert parse(body).markdown == "alpha beta gamma"


def test_nested_lists_are_indented() -> None:
    body = (
        b"<ul><li>alpha</li><li>beta<ul><li>beta-one</li><li>beta-two</li></ul></li>"
        b"<li>gamma</li></ul>"
    )
    assert parse(body).markdown == "- alpha\n- beta\n  - beta-one\n  - beta-two\n- gamma"


def test_ordered_lists_use_dash_items() -> None:
    body = b"<ol><li>one</li><li>two<ol><li>two-a</li></ol></li></ol>"
    assert parse(body).markdown == "- one\n- two\n  - two-a"


def test_links_become_markdown_links() -> None:
    body = b'<p>See <a href="https://example.test/x">the page</a> now.</p>'
    assert parse(body).markdown == "See [the page](https://example.test/x) now."


def test_link_text_is_trimmed_but_surrounding_spaces_survive() -> None:
    body = b'<p>a<a href="/rel">  b  </a>c</p>'
    assert parse(body).markdown == "a [b](/rel) c"


def test_scriptable_link_targets_are_not_emitted_as_links() -> None:
    body = (
        b'<p><a href="javascript:alert(1)">click</a>, '
        b'<a href="java&#9;script:alert(1)">bad</a> and <a href=" /ok ">ok</a></p>'
    )
    assert parse(body).markdown == "click, bad and [ok](/ok)"


@pytest.mark.parametrize(
    "tag",
    ["script", "style", "noscript", "template", "nav", "header", "footer", "aside", "form"],
)
def test_boilerplate_tags_are_dropped(tag: str) -> None:
    body = (
        f"<body><p>kept</p><{tag}><h2>dropped heading</h2>"
        f"<p>dropped text</p></{tag}><p>after</p></body>"
    ).encode()
    markdown = parse(body).markdown
    assert markdown == "kept\n\nafter"
    assert "dropped" not in markdown


def test_title_is_captured_and_removed_from_body() -> None:
    body = (
        b"<html><head><title>  Example &amp;  Guide </title></head><body><p>Body</p></body></html>"
    )
    parsed = parse(body)
    assert parsed.title == "Example & Guide"
    assert parsed.markdown == "Body"


def test_missing_or_empty_title_is_none() -> None:
    assert parse(b"<p>Body</p>").title is None
    assert parse(b"<title>   </title><p>Body</p>").title is None


def test_charset_parameter_decodes_body() -> None:
    body = "<p>caf\u00e9</p>".encode("latin-1")
    assert parse(body, "text/html; charset=iso-8859-1").markdown == "caf\u00e9"


def test_default_decoding_is_utf8_with_replacement() -> None:
    assert parse("<p>caf\u00e9</p>".encode()).markdown == "caf\u00e9"
    assert parse(b"<p>\xff</p>").markdown == "\ufffd"


def test_xhtml_content_type_is_accepted() -> None:
    body = b"<html><body><h1>X</h1></body></html>"
    assert parse(body, "application/xhtml+xml").markdown == "# X"


def test_oversize_body_is_rejected_before_decoding() -> None:
    parser = HtmlParser(max_bytes=10)
    with pytest.raises(ParseError, match="max_bytes"):
        parser.parse(b"<p>0123456789</p>", content_type="text/html; charset=no-such-codec", url=URL)


def test_default_byte_cap_is_five_megabytes() -> None:
    parser = HtmlParser()
    with pytest.raises(ParseError, match="max_bytes"):
        parser.parse(b"x" * 5_000_001, content_type=HTML, url=URL)


def test_unknown_charset_is_rejected() -> None:
    with pytest.raises(ParseError, match="charset"):
        parse(b"<p>x</p>", "text/html; charset=no-such-codec")


@pytest.mark.parametrize("content_type", ["application/pdf", "text/plain", "", "   "])
def test_unsupported_content_type_is_rejected(content_type: str) -> None:
    with pytest.raises(ParseError, match="content type"):
        parse(b"<p>x</p>", content_type)


def test_max_bytes_must_be_positive() -> None:
    with pytest.raises(ValueError, match="max_bytes"):
        HtmlParser(max_bytes=0)


def test_parse_and_chunk_uses_html_heading_paths() -> None:
    body = (
        b"<html><head><title>Guide</title></head><body>"
        b"<h1>Top</h1><p>intro</p><h2>Section</h2><p>body text</p>"
        b"</body></html>"
    )
    chunks = list(
        parse_and_chunk(body, content_type=HTML, url=URL, parser=HtmlParser(), min_tokens=1)
    )
    paths = [chunk.heading_path for chunk in chunks]
    assert ("Top",) in paths
    assert ("Top", "Section") in paths


def test_unclosed_dropped_tag_stops_at_enclosing_element_close() -> None:
    body = b"<body><div><header><p>dropped</p></div><p>after</p></body>"
    assert parse(body).markdown == "after"


def test_unclosed_dropped_tag_stops_at_body_close() -> None:
    body = b"<body><header><p>dropped</p></body><p>after</p>"
    assert parse(body).markdown == "after"


def test_pre_preserves_whitespace_in_a_fenced_code_block() -> None:
    body = b"<body><pre>a\n  b</pre><p>after</p></body>"
    assert parse(body).markdown == "```\na\n  b\n```\n\nafter"


def test_paragraph_line_starting_with_hash_is_escaped() -> None:
    body = b"<body><p># not a heading</p></body>"
    assert parse(body).markdown == "\\# not a heading"


def test_escaped_hash_text_is_not_a_heading_to_the_chunker() -> None:
    body = b"<body><p># not a heading</p></body>"
    chunks = list(parse_and_chunk(body, content_type=HTML, url=URL, parser=HtmlParser()))
    assert len(chunks) == 1
    assert chunks[0].heading_path == ()
    assert chunks[0].text == "\\# not a heading"


# AD-07: simple tables render as GFM pipe tables.


def test_simple_table_with_th_header_becomes_pipe_table() -> None:
    body = (
        b"<body><table><thead><tr><th>Plan</th><th>Price</th></tr></thead>"
        b"<tbody><tr><td>Basic</td><td>10</td></tr><tr><td>Pro</td><td>20</td></tr>"
        b"</tbody></table></body>"
    )
    assert parse(body).markdown == ("| Plan | Price |\n| --- | --- |\n| Basic | 10 |\n| Pro | 20 |")


def test_table_without_th_uses_first_row_as_header() -> None:
    body = b"<body><table><tr><td>a</td><td>b</td></tr><tr><td>c</td><td>d</td></tr></table>"
    assert parse(body).markdown == "| a | b |\n| --- | --- |\n| c | d |"


def test_table_cells_escape_pipes_and_collapse_newlines() -> None:
    body = b"<body><table><tr><th>k</th></tr><tr><td>x | y<br>z</td></tr></table></body>"
    assert parse(body).markdown == "| k |\n| --- |\n| x \\| y z |"


def test_table_rows_are_padded_to_widest_row() -> None:
    body = b"<body><table><tr><th>a</th></tr><tr><td>1</td><td>2</td><td>3</td></tr></table>"
    assert parse(body).markdown == "| a |  |  |\n| --- | --- | --- |\n| 1 | 2 | 3 |"


def test_table_sits_between_surrounding_blocks() -> None:
    body = b"<body><p>before</p><table><tr><td>a</td></tr></table><p>after</p></body>"
    assert parse(body).markdown == "before\n\n| a |\n| --- |\n\nafter"


@pytest.mark.parametrize(
    "body",
    [
        b"<body><table><tr><td colspan='2'>a</td></tr><tr><td>b</td><td>c</td></tr></table>",
        b"<body><table><tr><td rowspan='2'>a</td><td>b</td></tr><tr><td>c</td></tr></table>",
        b"<body><table><tr><td>a<table><tr><td>b</td></tr></table></td><td>c</td></tr></table>",
    ],
)
def test_complex_tables_fall_back_to_flattened_paragraphs(body: bytes) -> None:
    markdown = parse(body).markdown
    assert "|" not in markdown
    assert markdown.split("\n\n") == ["a", "b", "c"]


def _row_cells(line: str) -> list[str]:
    """Split a GFM row on unescaped pipes (a backslash escapes the next char)."""
    cells, current, i = [], "", 0
    while i < len(line):
        if line[i] == "\\" and i + 1 < len(line):
            current += line[i : i + 2]
            i += 2
            continue
        if line[i] == "|":
            cells.append(current)
            current = ""
        else:
            current += line[i]
        i += 1
    cells.append(current)
    return [c.strip() for c in cells[1:-1]]


def test_table_cell_escapes_backslash_before_pipe() -> None:
    body = b"<body><table><tr><th>k</th><th>v</th></tr><tr><td>a\\|b</td><td>c</td></tr></table>"
    lines = parse(body).markdown.split("\n")
    assert [len(_row_cells(line)) for line in lines] == [2, 2, 2]
    assert lines[2] == "| a\\\\\\|b | c |"


def test_table_cell_plain_backslash_is_escaped() -> None:
    body = b"<body><table><tr><th>path</th></tr><tr><td>a\\b</td></tr></table>"
    assert parse(body).markdown == "| path |\n| --- |\n| a\\\\b |"


@pytest.mark.parametrize(
    ("body", "paragraphs"),
    [
        (
            b"<body><table><caption>a</caption><tr><td>b</td><td>c</td></tr></table>",
            ["a", "b", "c"],
        ),
        # A pre block inside a cell keeps its fenced code form as its own paragraph.
        (
            b"<body><table><tr><td><pre>a</pre></td></tr><tr><td>b</td><td>c</td></tr></table>",
            ["```\na\n```", "b", "c"],
        ),
        (
            b"<body><table><tr><td>a</td></tr><tr><td>b</td><td>c</td></tr>",
            ["a", "b", "c"],
        ),
    ],
    ids=["caption", "pre-in-cell", "unclosed"],
)
def test_documented_fallbacks_produce_no_pipe_table(body: bytes, paragraphs: list[str]) -> None:
    markdown = parse(body).markdown
    assert "|" not in markdown
    assert markdown.split("\n\n") == paragraphs


def test_table_survives_parse_and_chunk_under_its_heading() -> None:
    body = (
        b"<body><h1>Guide</h1><p>intro</p><h2>Prices</h2>"
        b"<table><tr><th>Plan</th><th>Price</th></tr><tr><td>Basic</td><td>10</td></tr>"
        b"</table><h2>Next</h2><p>after</p></body>"
    )
    chunks = list(
        parse_and_chunk(body, content_type=HTML, url=URL, parser=HtmlParser(), min_tokens=1)
    )
    table = "| Plan | Price |\n| --- | --- |\n| Basic | 10 |"
    holders = [c for c in chunks if table in c.text]
    assert len(holders) == 1
    assert holders[0].heading_path == ("Guide", "Prices")


def test_form_holding_the_main_heading_is_kept() -> None:
    """A shop product page or a one-form site: the form is the page content (TEXT-717)."""
    body = (
        b"<body><header>menu</header><form action='/cart'><h1>Widget check</h1>"
        b"<p>Includes a report.</p><span>12,50 EUR</span><script>track()</script>"
        b"<nav>inner menu</nav></form><h2>Other products</h2>"
        b"<form action='/news'><h2>Newsletter</h2><label>Email</label></form></body>"
    )
    assert parse(body).markdown.split("\n\n") == [
        "# Widget check",
        "Includes a report.",
        "12,50 EUR",
        "## Other products",
    ]


@pytest.mark.parametrize(
    "body",
    [
        b"<body><form><nav><h1>Menu</h1></nav><label>Email</label></form><p>after</p></body>",
        b"<body><aside><form><h1>Ask us</h1></form></aside><p>after</p></body>",
        b"<body><div><form><label>Email</label></div><h1></h1><p>after</p></body>",
        b"<body><form><h1></h1><label>Email</label></form><p>after</p></body>",
    ],
    ids=["heading-in-dropped-child", "form-in-dropped-parent", "heading-after", "empty-heading"],
)
def test_form_without_its_own_main_heading_stays_dropped(body: bytes) -> None:
    assert parse(body).markdown == "after"


@pytest.mark.parametrize("outer", ["main", "article"])
def test_header_and_aside_of_the_content_are_kept(outer: str) -> None:
    """The HTML standard: only a ``header`` outside the content is the site's (TEXT-721)."""
    body = (
        f"<body><header>site menu</header><{outer}><header><h1>Widget checks</h1><p>On site.</p>"
        f"<nav>crumbs</nav></header><p>Text.</p><aside>Result: 5 days</aside>"
        f"<footer>tags</footer></{outer}><aside>site news</aside></body>"
    )
    assert parse(body.encode()).markdown.split("\n\n") == [
        "# Widget checks",
        "On site.",
        "Text.",
        "Result: 5 days",
    ]


def _filter_form(links: int) -> bytes:
    items = "".join(f"<p><a href='/n/{i}'>News {i}</a></p>" for i in range(links))
    return f"<body><form><nav><a href='/'>x</a></nav>{items}</form><p>after</p></body>".encode()


def test_form_around_a_list_of_results_is_kept() -> None:
    assert parse(_filter_form(5)).markdown.startswith("[News 0](/n/0)\n\n[News 1](/n/1)")


def test_form_with_a_few_links_stays_dropped() -> None:
    assert parse(_filter_form(4)).markdown == "after"


_UNCLOSED = {
    "li-in-form": ("<form><ul>", "<li><a href='/x'>item</a>", "</ul></form>"),
    "p-in-form": ("<main><form>", "<p>t<a href='/x'>item</a>", "</form></main>"),
    "header-in-form": ("<main><form>", "<header><a href='/x'>i</a>", "</form></main>"),
    "form-in-form": ("<main>", "<form><h1><a href='/x'>i</a>", "</main>"),
    "stray-end-tags": ("<form><h1>t</h1>", "<p>t</b>", "</form>"),
}


@pytest.mark.parametrize("shape", _UNCLOSED)
def test_work_grows_in_line_with_unclosed_tags(shape: str) -> None:
    """Executed lines of the parser module are counted, not time, so a busy box changes nothing."""
    before, repeated, after = _UNCLOSED[shape]

    def lines(count: int) -> int:
        body = f"<html><body>{before}{repeated * count}{after}".encode()
        seen = 0

        def trace(frame: FrameType, event: str, arg: object) -> Any:
            nonlocal seen
            if frame.f_code.co_filename != html_parser.__file__:
                return None
            seen += event == "line"
            return trace

        old = sys.gettrace()
        sys.settrace(trace)
        try:
            parse(body)
        finally:
            sys.settrace(old)
        return seen

    assert lines(400) < 2.2 * lines(200)


def test_links_and_heading_of_an_inner_form_count_for_the_outer_one() -> None:
    links = "<a href='/x'>x</a>" * 5
    text = parse(f"<body><form>A<div><form>{links}</form></div>C</form></body>".encode()).markdown
    assert text.split("\n\n") == ["A", "[x](/x)" * 5, "C"]
    body = "<body><form>A<div><form><h1>T</h1></form></div>C</form></body>"
    assert parse(body.encode()).markdown.split("\n\n") == ["A", "# T", "C"]


@pytest.mark.parametrize("bad_max_bytes", [True, False, 0, -1, 1.5, "10", None])
def test_constructor_rejects_bool_non_int_and_non_positive_max_bytes(
    bad_max_bytes: object,
) -> None:
    with pytest.raises(ValueError, match="max_bytes"):
        HtmlParser(max_bytes=bad_max_bytes)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_body", [None, "<p>x</p>", 123, bytearray(b"<p>x</p>")])
def test_parse_rejects_non_bytes_body(bad_body: object) -> None:
    with pytest.raises(ParseError, match="body"):
        HtmlParser().parse(bad_body, content_type=HTML, url=URL)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_url", [None, 123, b"https://example.test/page"])
def test_parse_rejects_non_str_url(bad_url: object) -> None:
    with pytest.raises(ParseError, match="url"):
        HtmlParser().parse(b"<p>x</p>", content_type=HTML, url=bad_url)  # type: ignore[arg-type]


@pytest.mark.parametrize("charset", ["hex", "base64", "zlib", "bz2", "utf-8\x00"])
def test_non_text_and_invalid_charset_codecs_raise_parse_error(charset: str) -> None:
    with pytest.raises(ParseError, match="charset"):
        parse(b"<p>x</p>", f"text/html; charset={charset}")


def test_decode_returning_non_str_raises_parse_error() -> None:
    class NonStrDecodeBytes(bytes):
        def decode(self, encoding: str = "utf-8", errors: str = "strict") -> Any:
            return b"not-a-str"

    with pytest.raises(ParseError, match="charset"):
        parse(NonStrDecodeBytes(b"<p>x</p>"), "text/html; charset=utf-8")
