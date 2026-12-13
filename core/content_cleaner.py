"""Structural Markdown cleaning before chunking (EQ-04, ARCHITECTURE.md §4 Parse & chunk).

Ported from the operator's TKontu/raappa ``src/services/extraction/content_cleaner.py``.
Two layers, language- and template-agnostic and deliberately conservative:

* Layer 1 (:data:`UNIVERSAL_PATTERNS`): structural patterns that are never real content —
  empty-alt images, skip-to-content links, bare link list items with a label of less than
  40 characters (a longer one is the title of a page, not a menu label) and bare image lines.
* Layer 2 (:func:`find_content_by_line_density`): scans from the top for the first run of
  ``min_content_lines`` low-link-density lines and treats everything before it as preamble
  (navigation). Returns 0 (keep everything) when no clear region is found.
  :func:`removed_spans` applies that preamble only when it contains at least one menu
  line, so short leading non-link lines ("Intro", "Price: 5") ahead of prose are kept. Of the
  preamble only menu lines go, and the headings and short lines between two of them: on a short
  page the first run of long lines can be the cookie notice at its end, and the page's own text
  stands before it (TEXT-721).

:func:`removed_spans` is the offset-preserving form the chunker uses: it returns the
``(start, end)`` ranges of the *original* text that the two layers would remove, so chunk
offsets keep indexing the page Markdown. Text with no matching pattern and content from the
first line yields no span, so such pages chunk byte-identically to before.
``_strip_structural_junk`` is the source's layer-1 string form (kept for test parity); its
combined string form (``clean_markdown_for_embedding``) is not ported, as
:func:`removed_spans` covers it.

Scale: pure functions over one already-bounded page (the Parser's caps apply); layer 2 scans
at most ``max_scan_lines`` lines.

Production caller: ``_word_sections`` in :mod:`core.chunking` (via :func:`removed_spans`).
"""

from __future__ import annotations

import re
from typing import Final

# Layer 1: universal safe patterns (structural, never real content).
UNIVERSAL_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    # Empty-alt images: ![](url) — logos, tracking pixels, spacers.
    re.compile(r"!\[\]\(https?://[^)]+\)\s*", re.IGNORECASE),
    # Skip-to-content accessibility links.
    re.compile(r"^\[Skip to [^\]]*\]\([^)]*\)\s*\n?", re.MULTILINE | re.IGNORECASE),
    # Bare link list items: "* [Link](url)" with nothing after (described items are kept).
    re.compile(
        r"^(?:[\*\-]\s+)\[([^\]]{1,39})\]\([^)]*(?:\([^)]*\)[^)]*)*\)\s*$",
        re.MULTILINE,
    ),
    # Bare image lines: "![alt](url)" alone on a line.
    re.compile(r"^!\[[^\]]*\]\([^)]+\)\s*$", re.MULTILINE),
)

_MD_LINK: Final = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_BARE_URL: Final = re.compile(r"(?<!\()https?://\S+")


def compute_line_link_density(line: str) -> float:
    """Ratio of Markdown link syntax and bare-URL characters to all characters (0.0–1.0)."""
    if not line:
        return 0.0
    link_chars = sum(len(m.group(0)) for m in _MD_LINK.finditer(line))
    link_chars += sum(len(m.group(0)) for m in _BARE_URL.finditer(line))
    return min(1.0, link_chars / len(line))


_DENSITY_THRESHOLD: Final = 0.4
_MIN_LINE_LENGTH: Final = 20
_MIN_TEXT_BESIDE_LINKS: Final = 60  # characters; a breadcrumb or a button row has less
_TITLE_ITEM: Final = re.compile(r"[*-]\s+\[[^\]]{40,}\]\([^)]*\)$")  # what layer 1 keeps
_HEADING: Final = re.compile(r"#{1,6}\s+\S")


def find_content_by_line_density(
    content: str,
    min_content_lines: int = 3,
    density_threshold: float = _DENSITY_THRESHOLD,
    min_line_length: int = _MIN_LINE_LENGTH,
    max_scan_lines: int = 200,
) -> int:
    """Return the character offset where real content begins, or 0 when unclear.

    Content lines have link density below ``density_threshold`` and at least
    ``min_line_length`` stripped characters; the first run of ``min_content_lines``
    consecutive such lines (short and blank lines neither count nor break a run) marks
    the start.
    """
    if not content:
        return 0
    lines = content.split("\n")
    consecutive = 0
    start_line = 0
    for i, line in enumerate(lines[:max_scan_lines]):
        stripped = line.strip()
        if len(stripped) < min_line_length:
            continue
        if compute_line_link_density(stripped) < density_threshold:
            if consecutive == 0:
                start_line = i
            consecutive += 1
            if consecutive >= min_content_lines:
                return sum(len(lines[j]) + 1 for j in range(start_line))
        else:
            consecutive = 0
    return 0


def _merge(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _pattern_spans(content: str) -> list[tuple[int, int]]:
    return _merge(
        [
            m.span()
            for pattern in UNIVERSAL_PATTERNS
            for m in pattern.finditer(content)
            if m.group(0)
        ]
    )


def _blank_spans(content: str, spans: list[tuple[int, int]]) -> str:
    """``content`` with each span's non-newline characters replaced by spaces (same length)."""
    if not spans:
        return content
    parts: list[str] = []
    position = 0
    for start, end in spans:
        parts.append(content[position:start])
        parts.append(re.sub(r"[^\n]", " ", content[start:end]))
        position = end
    parts.append(content[position:])
    return "".join(parts)


def _beside_links(line: str) -> int:
    """Characters of a stripped line outside its links."""
    return len(_BARE_URL.sub("", _MD_LINK.sub("", line)).strip())


def _is_menu_line(line: str) -> bool:
    """Whether a stripped line is mostly links, with neither a sentence nor a title in it."""
    if compute_line_link_density(line) < _DENSITY_THRESHOLD or _TITLE_ITEM.match(line):
        return False
    return _beside_links(line) < _MIN_TEXT_BESIDE_LINKS


def _menu_spans(content: str, end: int) -> list[tuple[int, int]]:
    """The menu lines of ``content[:end]`` and the short lines and headings that belong to them.

    A heading or short line is menu only when the next longer lines on both sides are menu.
    """
    spans: list[tuple[int, int]] = []
    between: list[tuple[int, int]] = []  # headings and short lines since the last longer line
    after_menu = False
    start = 0
    for line in content[:end].splitlines(keepends=True):
        stripped = line.strip()
        span = (start, start + len(line))
        start = span[1]
        menu = _is_menu_line(stripped)
        title = _HEADING.match(stripped) and _beside_links(stripped) < _MIN_TEXT_BESIDE_LINKS
        if title or (not menu and len(stripped) < _MIN_LINE_LENGTH):
            between.append(span)
            continue
        if menu:
            spans.append(span)
            if after_menu:
                spans.extend(between)
        between, after_menu = [], menu
    return _merge(spans)


def removed_spans(content: str) -> list[tuple[int, int]]:
    """Sorted, non-overlapping ``(start, end)`` ranges of ``content`` layers 1 and 2 remove.

    Layer 2 runs on the text with layer-1 matches blanked out, so offsets stay those of
    ``content``. An empty list means the page is untouched.
    """
    if not content:
        return []
    spans = _pattern_spans(content)
    blanked = _blank_spans(content, spans)
    offset = find_content_by_line_density(blanked)
    if offset > 0 and any(_is_menu_line(line.strip()) for line in blanked[:offset].split("\n")):
        spans = _merge([*spans, *_menu_spans(blanked, offset)])
    return spans


def _strip_structural_junk(content: str) -> str:
    """Layer 1 only: remove universal structural patterns and collapse blank runs."""
    if not content:
        return content
    cleaned = content
    for pattern in UNIVERSAL_PATTERNS:
        cleaned = pattern.sub("", cleaned)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()
