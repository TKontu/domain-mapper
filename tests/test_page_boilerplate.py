"""EQ-02 page-local boilerplate filter at chunking (consent banners, debug dumps)."""

from __future__ import annotations

from core.page_boilerplate import is_page_boilerplate

from adapters.parser import ParsedDocument, ParsedPage
from core.chunking import chunk_document

CONSENT = (
    "We use cookies to improve your experience and analyse traffic. "
    "Accept all / Reject / Manage preferences"
)
DEBUG = "{{ page.title }}\n{{ widget_id }}\nArray ( [key] => value [other] => 2 )"
TRACE = (
    "Traceback (most recent call last):\n"
    '  File "app.py", line 10, in handler\n'
    "    at render (template.js:42:7)"
)
PROSE_COOKIE = "The bakery sells fresh cookies every morning alongside bread and cakes."
CONTENT = "The example organisation provides maintenance services across three regions."


def _doc(markdown: str) -> ParsedDocument:
    return ParsedDocument(markdown=markdown, pages=(), title=None, parser="test")


def test_classifier_flags_banner_and_dumps_but_keeps_prose() -> None:
    assert is_page_boilerplate(CONSENT)
    assert is_page_boilerplate(DEBUG)
    assert is_page_boilerplate(TRACE)
    assert not is_page_boilerplate(PROSE_COOKIE)
    assert not is_page_boilerplate(CONTENT)
    assert not is_page_boilerplate("We accept all major cards and never reject a returned item.")
    assert not is_page_boilerplate("Write {{ name }} in the greeting field to personalise mails.")


def test_banner_and_debug_sections_produce_no_chunk_text() -> None:
    markdown = (
        f"# About\n\n{CONTENT}\n\n{PROSE_COOKIE}\n\n{CONSENT}\n\n"
        f"## Debug\n\n{DEBUG}\n\n{TRACE}\n\n## Services\n\n{CONTENT}\n"
    )
    chunks = list(chunk_document(_doc(markdown)))
    joined = "\n".join(chunk.text for chunk in chunks)
    assert CONTENT in joined
    assert PROSE_COOKIE in joined
    for needle in ("We use cookies", "Manage preferences", "{{", "=>", "Traceback", "line 10"):
        assert needle not in joined
    for chunk in chunks:
        assert markdown[chunk.char_start : chunk.char_end] == chunk.text
    assert [chunk.seq for chunk in chunks] == list(range(len(chunks)))


def test_boilerplate_is_dropped_per_page() -> None:
    page = ParsedPage(number=1, markdown=f"{CONSENT}\n\n{CONTENT}\n")
    document = ParsedDocument(markdown=page.markdown, pages=(page,), title=None, parser="test")
    chunks = list(chunk_document(document))
    assert [chunk.text for chunk in chunks] == [CONTENT]


def test_clean_pages_chunk_byte_identically_to_before() -> None:
    # Golden values recorded by running the base (a5e8ca1) chunker on this document.
    long_body = " ".join(f"w{i}" for i in range(25))
    markdown = (
        f"Intro {PROSE_COOKIE}\n\n# A\n\n{CONTENT}\n\n## B\n\n{long_body}\n\n{long_body}\n\n"
        f"# C\n\nshort\n"
    )
    got = [
        (c.seq, c.page, c.heading_path, c.char_start, c.char_end)
        for c in chunk_document(_doc(markdown), max_tokens=30, min_tokens=10, overlap_tokens=5)
    ]
    assert got == GOLDEN


GOLDEN: list[tuple[int, int | None, tuple[str, ...], int, int]] = [
    (0, None, (), 0, 77),
    (1, None, ("A",), 84, 160),
    (2, None, ("A", "B"), 168, 257),
    (3, None, ("A", "B"), 238, 348),
    (4, None, ("C",), 355, 360),
]
