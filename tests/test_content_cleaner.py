"""Tests for core.content_cleaner (EQ-04).

Adapted from the operator's TKontu/raappa ``tests/test_content_cleaner.py``; the
offset-preserving :func:`removed_spans` and the chunker wiring are new here.
"""

from __future__ import annotations

import pytest

from adapters.parser import ParsedDocument
from core.chunking import chunk_document
from core.content_cleaner import (
    compute_line_link_density,
    find_content_by_line_density,
    removed_spans,
    _strip_structural_junk,
)

NAV = "\n".join(
    [
        "[Home](/) [Products](/products) [About](/about)",
        "[Contact](/contact) [Careers](/careers) [News](/news)",
        "[Support](/support) [Investors](/investors) [Blog](/blog)",
        "[Partners](/partners) [Resources](/resources)",
        "",
        "# About Our Company",
        "We build high-quality example widgets for everyone.",
        "Our products serve customers worldwide today.",
        "Founded long ago, we have decades of experience.",
    ]
)


# Layer 1


def test_strips_empty_alt_images() -> None:
    result = _strip_structural_junk("Hello ![](https://example.com/pixel.png) world")
    assert "pixel.png" not in result
    assert "Hello" in result and "world" in result


def test_strips_skip_links() -> None:
    assert "Skip to" not in _strip_structural_junk("[Skip to content](#main)\n\n# Welcome")
    result = _strip_structural_junk("[Skip to main content](#main)\nReal content here")
    assert "Skip to" not in result and "Real content here" in result


def test_strips_bare_link_list_items() -> None:
    result = _strip_structural_junk("* [Products](/products)\n* [About](/about)\nReal paragraph.")
    assert "[Products]" not in result and "[About]" not in result
    assert "Real paragraph." in result
    result = _strip_structural_junk("- [Home](/)\n- [Contact](/contact)\nParagraph.")
    assert "[Home]" not in result and "[Contact]" not in result and "Paragraph." in result


def test_preserves_described_link_list_items() -> None:
    result = _strip_structural_junk("* [Products](/products) — Our full catalog\n* [About](/about)")
    assert "Our full catalog" in result


def test_strips_bare_image_lines_keeps_inline() -> None:
    result = _strip_structural_junk("Text above\n![Logo](https://example.com/logo.png)\nText below")
    assert "![Logo]" not in result and "Text above" in result and "Text below" in result
    assert "chart" in _strip_structural_junk("See our ![chart](chart.png) for details.")


def test_collapses_newlines_and_edge_inputs() -> None:
    assert "\n\n\n" not in _strip_structural_junk("One\n\n\n\n\nTwo")
    assert _strip_structural_junk("") == ""
    assert _strip_structural_junk("   \n  \n  ") == ""


# Layer 2


def test_link_density() -> None:
    assert compute_line_link_density("This is plain text with no links.") == 0.0
    assert compute_line_link_density("[Click here](https://example.com)") > 0.7
    mixed = compute_line_link_density("Read about [products](https://example.com/p) and features")
    assert 0.1 < mixed < 0.7
    assert compute_line_link_density("Visit https://example.com/page for info") > 0.0
    assert compute_line_link_density("") == 0.0
    assert compute_line_link_density("[A](url1) [B](url2) [C](url3)") > 0.5


def test_content_starts_immediately() -> None:
    text = "A long paragraph about example widgets.\nAnother line about products.\nMore content."
    assert find_content_by_line_density(text + " with details here") == 0


def test_skips_nav_preamble() -> None:
    offset = find_content_by_line_density(NAV)
    assert offset > 0
    assert "About Our Company" in NAV[offset:] or "widgets" in NAV[offset:]


def test_conservative_without_content() -> None:
    assert find_content_by_line_density("") == 0
    assert find_content_by_line_density("\n".join(["[Link1](url1) [Link2](url2)"] * 5)) == 0


def test_language_agnostic() -> None:
    text = "\n".join(
        [
            "[Startseite](/) [Produkte](/produkte) [Kontakt](/kontakt)",
            "[Über uns](/ueber-uns) [Karriere](/karriere)",
            "",
            "# Über unser Unternehmen",
            "Wir sind ein führender Hersteller von Beispielwaren.",
            "Unsere Produkte werden weltweit eingesetzt.",
            "Gegründet vor langer Zeit, mit jahrzehntelanger Erfahrung.",
        ]
    )
    offset = find_content_by_line_density(text)
    assert offset > 0 and "Unternehmen" in text[offset:]


def test_removed_spans_combine_layers() -> None:
    text = "\n".join(
        [
            "[Skip to content](#main)",
            "![](https://example.com/tracking.png)",
            "* [Home](/)",
            "[Nav1](url1) [Nav2](url2) [Nav3](url3) [Nav4](url4)",
            "",
            NAV,
        ]
    )
    kept, position = [], 0
    for start, end in removed_spans(text):
        kept.append(text[position:start])
        position = end
    result = "".join([*kept, text[position:]])
    assert "Skip to" not in result and "tracking.png" not in result and "[Nav1]" not in result
    assert "widgets" in result


# Offset-preserving spans and chunker wiring


def test_removed_spans_empty_for_clean_text() -> None:
    assert removed_spans("") == []
    assert removed_spans("# Title\n\nPlain prose with [one link](/x) inside a sentence.\n") == []


def test_removed_spans_index_original() -> None:
    text = "Intro words\n![](https://example.com/p.png)\nOutro words"
    spans = removed_spans(text)
    assert len(spans) == 1
    start, end = spans[0]
    assert text[start:end].startswith("![](https://example.com/p.png)")


def _doc(markdown: str) -> ParsedDocument:
    return ParsedDocument(markdown=markdown, pages=(), title=None, parser="test")


def _texts(markdown: str) -> list[str]:
    return [c.text for c in chunk_document(_doc(markdown))]


def test_chunking_drops_cleaned_text_before_cutting() -> None:
    chunks = list(chunk_document(_doc(NAV)))
    joined = " ".join(c.text for c in chunks)
    assert "[Home]" not in joined and "widgets" in joined
    for chunk in chunks:
        assert NAV[chunk.char_start : chunk.char_end] == chunk.text


def test_chunking_trailing_junk_not_spanned() -> None:
    text = "Alpha words here\n* [Home](/)\n\nBeta words here"
    chunks = _texts(text)
    assert all("[Home]" not in t for t in chunks)
    assert "Alpha words here" in chunks and "Beta words here" in chunks


def test_chunking_clean_page_byte_identical(monkeypatch: pytest.MonkeyPatch) -> None:
    import core.chunking

    body = " ".join(f"word{i}" for i in range(700))
    text = (
        "# Title\n\nPlain prose with a [link](/x) in it.\n\n"
        f"## Long\n\n{body}\n\n## Short\n\nMore prose here.\n"
    )
    assert removed_spans(text) == []
    with_cleaner = list(chunk_document(_doc(text), max_tokens=200, min_tokens=50))
    monkeypatch.setattr(core.chunking, "removed_spans", lambda _source: [])
    without = list(chunk_document(_doc(text), max_tokens=200, min_tokens=50))
    assert with_cleaner == without
    assert len(without) > 3


PROSE = "\n".join(f"This is prose line number {i} with enough length." for i in range(3))


def test_removed_spans_keeps_short_leading_lines() -> None:
    text = "Intro\n\nPrice: 5\n\n" + PROSE
    assert find_content_by_line_density(text) > 0
    assert removed_spans(text) == []


def test_removed_spans_removes_link_dense_preamble() -> None:
    spans = removed_spans(NAV)
    assert spans and spans[0][0] == 0
    assert "[Home]" in NAV[: spans[0][1]]
    assert "widgets" not in NAV[: spans[0][1]]


def test_chunking_short_leading_lines_byte_identical(monkeypatch: pytest.MonkeyPatch) -> None:
    import core.chunking

    text = "Intro\n\nPrice: 5\n\n" + PROSE + "\n"
    with_cleaner = list(chunk_document(_doc(text), max_tokens=200, min_tokens=5))
    monkeypatch.setattr(core.chunking, "removed_spans", lambda _source: [])
    without = list(chunk_document(_doc(text), max_tokens=200, min_tokens=5))
    assert with_cleaner == without
    assert any("Intro" in c.text for c in with_cleaner)


# TEXT-721: the page's own text ahead of the first run of long lines is not menu

MENU = "[Home](/) [Widgets](/widgets) [Contact us](/contact)"
NOTICE = "\n\n".join(f"We store setting number {i} on your device for a year." for i in range(3))


def _stored(markdown: str) -> str:
    return " ".join(" ".join((*c.heading_path, c.text)) for c in chunk_document(_doc(markdown)))


def test_text_before_a_notice_is_kept() -> None:
    text = (
        f"{MENU}\n\n# Widget checks\n\nWe check widgets of every size on site.\n\n"
        f"[Read more](/checks)\n\n{NOTICE}"
    )
    joined = _stored(text)
    assert "Widget checks" in joined and "of every size on site" in joined
    assert "[Home]" not in joined and "[Read more]" not in joined


def test_teasers_with_linked_headings_are_kept() -> None:
    teasers = "\n\n".join(
        f"## [Customer {n}](/c/{n})\n\nCustomer {n} uses our widgets daily.\n\n[Read more](/c/{n})"
        for n in ("Alfa", "Beta")
    )
    joined = _stored(f"{MENU}\n\n{teasers}\n\n{NOTICE}")
    assert "[Customer Alfa]" in joined and "Customer Beta uses our widgets daily." in joined
    assert "[Read more]" not in joined


def test_short_lines_and_headings_go_only_with_the_menu_around_them() -> None:
    text = f"{MENU}\n\n## Our sites\n\nMenu\n\n{MENU}\n\nCheck: 12 EUR\n\n{NOTICE}"
    joined = _stored(text)
    assert "Our sites" not in joined and "Menu" not in joined
    assert "Check: 12 EUR" in joined


def test_sentence_with_a_long_link_target_is_text() -> None:
    sentence = (
        "Our tool shows whether a widget must be registered and which plan it needs, see the"
        f" [guide](https://example.com/{'long-path/' * 12})."
    )
    assert compute_line_link_density(sentence) >= 0.4
    assert sentence in _stored(f"{MENU}\n\n{sentence}\n\n{NOTICE}")


def test_list_of_linked_titles_is_kept_and_menu_labels_are_not() -> None:
    title = "- [How a small widget maker cut its repair times in half](/stories/1)"
    joined = _stored(f"- [Services](/s)\n- [About us](/a)\n{title}\n\n{NOTICE}")
    assert title in joined
    assert "[Services]" not in joined and "[About us]" not in joined
