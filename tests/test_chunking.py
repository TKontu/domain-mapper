"""Tests for heading-aware Markdown chunking (CH-01)."""

from __future__ import annotations

import pytest

from adapters.parser import ParsedDocument, ParsedPage
from core.chunking import Chunk, chunk_document
from core.content_cleaner import removed_spans


def make_document(markdown: str, pages: tuple[ParsedPage, ...] = ()) -> ParsedDocument:
    return ParsedDocument(markdown=markdown, pages=pages, title=None, parser="test")


def sources(document: ParsedDocument) -> dict[int | None, str]:
    if document.pages:
        return {page.number: page.markdown for page in document.pages}
    return {None: document.markdown}


def assert_offsets(document: ParsedDocument, chunks: list[Chunk]) -> None:
    """Every chunk's text must be the exact slice it claims in its source."""
    by_page = sources(document)
    for chunk in chunks:
        assert by_page[chunk.page][chunk.char_start : chunk.char_end] == chunk.text


def assert_sequence(chunks: list[Chunk]) -> None:
    assert [chunk.seq for chunk in chunks] == list(range(len(chunks)))


def test_chunk_is_a_frozen_dataclass() -> None:
    chunk = Chunk(
        seq=0,
        text="text",
        page=None,
        heading_path=("A",),
        char_start=0,
        char_end=4,
    )
    assert chunk.heading_path == ("A",)
    with pytest.raises(AttributeError):
        chunk.text = "other"  # type: ignore[misc]


def test_nested_heading_paths_and_no_merging() -> None:
    document = make_document(
        "# A\n\nintro under a\n\n## B\n\ntext under b\n\n### C\n\ntext under c\n"
    )
    chunks = list(chunk_document(document, min_tokens=1))

    assert [chunk.heading_path for chunk in chunks] == [
        ("A",),
        ("A", "B"),
        ("A", "B", "C"),
    ]
    assert [chunk.text for chunk in chunks] == [
        "intro under a",
        "text under b",
        "text under c",
    ]
    assert [chunk.page for chunk in chunks] == [None, None, None]
    assert_sequence(chunks)
    assert_offsets(document, chunks)


def test_preamble_before_first_heading_has_empty_path() -> None:
    document = make_document("preamble text\n\n# A\n\nbody text\n")
    chunks = list(chunk_document(document, min_tokens=1))

    assert [chunk.heading_path for chunk in chunks] == [(), ("A",)]
    assert [chunk.text for chunk in chunks] == ["preamble text", "body text"]


def test_pages_keep_numbers_and_per_page_offsets() -> None:
    page_one = "# One\n\nalpha beta gamma\n"
    page_two = "## Two\n\ndelta epsilon\n"
    document = make_document(
        markdown="this markdown is ignored when pages are present",
        pages=(
            ParsedPage(number=1, markdown=page_one),
            ParsedPage(number=2, markdown=page_two),
        ),
    )
    chunks = list(chunk_document(document, min_tokens=1))

    assert [chunk.page for chunk in chunks] == [1, 2]
    assert [chunk.heading_path for chunk in chunks] == [("One",), ("Two",)]
    assert [chunk.text for chunk in chunks] == ["alpha beta gamma", "delta epsilon"]
    assert chunks[0].char_start == page_one.index("alpha")
    assert chunks[1].char_start == page_two.index("delta")
    assert_sequence(chunks)
    assert_offsets(document, chunks)


def test_a_chunk_never_spans_a_heading_boundary() -> None:
    document = make_document("# A\n\nalpha\n\n# B\n\nbeta\n")
    chunks = list(chunk_document(document, min_tokens=1))

    assert all("# B" not in chunk.text and "beta" not in chunk.text for chunk in chunks[:1])
    assert chunks[0].text == "alpha"
    assert chunks[1].text == "beta"


def test_oversized_section_splits_with_word_overlap() -> None:
    paragraphs = [" ".join(f"p{index}w{word}" for word in range(30)) for index in range(6)]
    markdown = "# Long\n\n" + "\n\n".join(paragraphs) + "\n"
    document = make_document(markdown)

    chunks = list(chunk_document(document, max_tokens=50, min_tokens=20, overlap_tokens=10))

    assert len(chunks) > 1
    assert all(len(chunk.text.split()) <= 50 for chunk in chunks)
    assert all(chunk.heading_path == ("Long",) for chunk in chunks)
    for previous, following in zip(chunks, chunks[1:], strict=False):
        previous_words = previous.text.split()
        following_words = following.text.split()
        assert previous_words[-10:] == following_words[:10]
    assert_sequence(chunks)
    assert_offsets(document, chunks)


def test_oversized_paragraph_splits_at_word_boundaries() -> None:
    paragraph = " ".join(f"word{index}" for index in range(130))
    document = make_document("# Big\n\n" + paragraph + "\n")

    chunks = list(chunk_document(document, max_tokens=50, min_tokens=20, overlap_tokens=10))

    assert len(chunks) == 3
    assert [len(chunk.text.split()) for chunk in chunks] == [50, 50, 50]
    assert_sequence(chunks)
    assert_offsets(document, chunks)


@pytest.mark.parametrize("fence", ["```", "~~~"])
def test_headings_inside_fenced_code_are_not_headings(fence: str) -> None:
    markdown = f"# Real\n\ntext before\n\n{fence}\n# not a heading\n{fence}\n\ntext after\n"
    document = make_document(markdown)

    chunks = list(chunk_document(document))

    assert len(chunks) == 1
    assert chunks[0].heading_path == ("Real",)
    assert "# not a heading" in chunks[0].text
    assert "text after" in chunks[0].text
    assert_offsets(document, chunks)


def test_empty_and_whitespace_only_documents_have_no_chunks() -> None:
    assert list(chunk_document(make_document(""))) == []
    assert list(chunk_document(make_document("   \n\n\t\n \n"))) == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_tokens": 0},
        {"max_tokens": -5},
        {"overlap_tokens": -1},
        {"overlap_tokens": 600},
        {"max_tokens": 100, "overlap_tokens": 100},
        {"max_tokens": 100, "min_tokens": 101},
    ],
)
def test_invalid_parameters_raise_value_error(kwargs: dict[str, int]) -> None:
    with pytest.raises(ValueError):
        chunk_document(make_document("some text"), **kwargs)


def test_offsets_hold_for_a_mixed_document() -> None:
    document = make_document(
        "preamble\n\n"
        "# A\n\nfirst paragraph\n\nsecond paragraph\n\n"
        "## B\n\n```\n# code\nbody\n```\n\n"
        "# C\n\nlast words here\n"
    )
    chunks = list(chunk_document(document, min_tokens=1))

    assert len(chunks) == 4
    assert_offsets(document, chunks)
    assert_sequence(chunks)


def test_adjacent_short_sections_merge_with_shared_heading_prefix() -> None:
    markdown = "# A\n\n## B\n\nalpha beta\n\n## C\n\ngamma delta\n"
    document = make_document(markdown)
    chunks = list(chunk_document(document, max_tokens=50, min_tokens=10, overlap_tokens=5))

    assert len(chunks) == 1
    assert chunks[0].heading_path == ("A",)
    # The shared path no longer names B, so its line is part of the text (TEXT-721).
    assert chunks[0].text == "## B\n\nalpha beta\n\n## C\n\ngamma delta"
    assert chunks[0].char_start == markdown.index("## B")
    assert_offsets(document, chunks)


def test_short_last_section_merges_into_the_preceding_one() -> None:
    long_body = " ".join(f"w{i}" for i in range(12))
    markdown = f"# A\n\n{long_body}\n\n# B\n\ntail\n"
    document = make_document(markdown)
    chunks = list(chunk_document(document, max_tokens=50, min_tokens=10, overlap_tokens=5))

    assert len(chunks) == 1
    assert chunks[0].heading_path == ()
    assert chunks[0].text.endswith("# B\n\ntail")
    assert_offsets(document, chunks)


def test_short_sections_never_merge_across_pages() -> None:
    document = make_document(
        markdown="",
        pages=(
            ParsedPage(number=1, markdown="# A\n\nalpha\n"),
            ParsedPage(number=2, markdown="# A\n\nbeta\n"),
        ),
    )
    chunks = list(chunk_document(document, max_tokens=50, min_tokens=10, overlap_tokens=5))

    assert [(chunk.page, chunk.text) for chunk in chunks] == [(1, "alpha"), (2, "beta")]
    assert_offsets(document, chunks)


def test_merging_never_exceeds_max_tokens() -> None:
    sections = "".join(
        f"## S{i}\n\n" + " ".join(f"s{i}w{j}" for j in range(4)) + "\n\n" for i in range(10)
    )
    document = make_document("# Top\n\n" + sections)
    chunks = list(chunk_document(document, max_tokens=12, min_tokens=8, overlap_tokens=2))

    assert len(chunks) > 1
    assert all(len(chunk.text.split()) <= 12 for chunk in chunks)
    assert all(chunk.heading_path[:1] == ("Top",) for chunk in chunks)
    joined = " ".join(chunk.text for chunk in chunks)
    assert all(f"s{i}w{j}" in joined for i in range(10) for j in range(4))
    assert_offsets(document, chunks)
    assert_sequence(chunks)


def test_long_sections_are_not_merged() -> None:
    body_a = " ".join(f"a{i}" for i in range(12))
    body_b = " ".join(f"b{i}" for i in range(12))
    document = make_document(f"# A\n\n{body_a}\n\n# B\n\n{body_b}\n")
    chunks = list(chunk_document(document, max_tokens=50, min_tokens=10, overlap_tokens=5))

    assert [chunk.text for chunk in chunks] == [body_a, body_b]


_LINKS = " ".join(f"[Item {n}](/p{n})" for n in range(1, 9))
_BODY = "\n".join(" ".join(f"word{line}x{n}" for n in range(12)) for line in range(4))


def test_heading_inside_removed_preamble_does_not_set_heading_path() -> None:
    markdown = f"{_LINKS}\n\n# Menu\n\n{_LINKS}\n\n{_BODY}\n"
    menu_at = markdown.index("# Menu")
    assert any(start <= menu_at < end for start, end in removed_spans(markdown))

    chunks = list(chunk_document(make_document(markdown)))

    assert chunks
    assert all("Menu" not in chunk.heading_path for chunk in chunks)


def test_heading_outside_removed_preamble_still_sets_heading_path() -> None:
    markdown = f"{_LINKS}\n\n# Menu\n\n{_LINKS}\n\n{_BODY}\n\n# Details\n\n{_BODY}\n"

    chunks = list(chunk_document(make_document(markdown), min_tokens=10, overlap_tokens=5))

    assert any(chunk.heading_path == ("Details",) for chunk in chunks)
    assert all("Menu" not in chunk.heading_path for chunk in chunks)


def test_word_partly_overlapping_removed_span_keeps_outside_parts() -> None:
    markdown = "Logo![](https://x/y.png)Home rest of text"
    assert [markdown[s:e] for s, e in removed_spans(markdown)] == ["![](https://x/y.png)"]

    chunks = list(chunk_document(make_document(markdown)))

    assert_offsets(make_document(markdown), chunks)
    texts = [chunk.text for chunk in chunks]
    assert any("Logo" in text for text in texts)
    assert any(text.startswith("Home") for text in texts)
    assert all("![](" not in text and "png" not in text for text in texts)


def test_split_removed_trims_partial_words_and_flags_cut() -> None:
    from core.chunking import _split_removed

    # "ab#cd ef": removed range covers "#" inside the first token.
    words = [(0, 5), (6, 8)]
    removed = [(2, 3)]
    assert list(_split_removed(words, removed, [2])) == [
        ([(0, 2)], False),
        ([(3, 5), (6, 8)], True),
    ]


def test_split_removed_fully_covered_token_yields_no_empty_piece() -> None:
    from core.chunking import _split_removed

    words = [(0, 4), (5, 9), (10, 14)]
    removed = [(5, 9)]
    assert list(_split_removed(words, removed, [5])) == [
        ([(0, 4)], False),
        ([(10, 14)], True),
    ]
    # Removed range starting mid-token and running past the token's end.
    assert list(_split_removed([(0, 4), (5, 9)], [(2, 7)], [2])) == [
        ([(0, 2)], False),
        ([(7, 9)], True),
    ]
    # Token entirely inside two adjacent removed ranges: nothing kept, cut signalled.
    assert list(_split_removed([(0, 4)], [(0, 2), (2, 4)], [0, 2])) == [([], True)]


# TEXT-721: a heading is text when no chunk's heading path carries it


def test_headings_without_text_below_them_are_kept() -> None:
    markdown = "# Checks\n\n## Widgets up to 2 m\n\n## Lifting gear\n\n## Contact\n\nCall us.\n"
    chunks = list(chunk_document(make_document(markdown)))
    assert [c.text for c in chunks] == ["## Widgets up to 2 m\n\n## Lifting gear\n\n## Contact\n\nCall us."]
    assert chunks[0].heading_path == ("Checks",)
    assert markdown[chunks[0].char_start : chunks[0].char_end] == chunks[0].text


def test_heading_at_the_end_is_kept() -> None:
    markdown = f"# Checks\n\n{_BODY}\n\n## Lifting gear\n"
    assert "## Lifting gear" in " ".join(c.text for c in chunk_document(make_document(markdown)))


def test_heading_path_holds_an_empty_parent_heading_once() -> None:
    chunks = list(chunk_document(make_document("# Checks\n\n## Widgets\n\nEvery size.\n")))
    assert [(c.heading_path, c.text) for c in chunks] == [(("Checks", "Widgets"), "Every size.")]


def test_paragraph_in_a_heading_style_is_text() -> None:
    long = "##### " + " ".join(f"word{i}" for i in range(30))
    chunks = list(chunk_document(make_document(f"# News\n\n{long}\n\nMore.\n")))
    assert [(c.heading_path, c.text) for c in chunks] == [(("News",), f"{long}\n\nMore.")]


def test_text_dropped_before_a_heading_is_never_joined_over() -> None:
    banner = "We use cookies. Accept all or reject all, see the cookie policy."
    markdown = f"# A\n\nFirst words.\n\n{banner}\n\n## B\n\n### C\n\nLast words.\n"
    chunks = list(chunk_document(make_document(markdown)))
    assert [c.text for c in chunks] == ["First words.", "Last words."]


def test_cookie_notice_starts_its_own_chunk() -> None:
    """So it is the same chunk on every page, and the repeat strip finds it (TEXT-721)."""
    notice = (
        "We use cookies to personalise content and ads and to analyse our traffic. You can"
        " change your settings or withdraw your consent."
    )
    tails = []
    for words in (5, 80):
        body = " ".join(f"w{i}" for i in range(words))
        markdown = f"# Page {words}\n\n{body}\n\n{notice}\n\n## Cookie list\n\nOne per visit.\n"
        chunks = list(chunk_document(make_document(markdown)))
        assert [c.text for c in chunks][0] == body
        tails.append([c.text for c in chunks][1:])
    assert tails[0] == tails[1] == [f"{notice}\n\n## Cookie list\n\nOne per visit."]
